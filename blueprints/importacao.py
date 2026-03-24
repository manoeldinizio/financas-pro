from __future__ import annotations

import os
import re
import uuid
from urllib.parse import urlencode
import sqlite3
import tempfile
from datetime import datetime
from io import BytesIO
from typing import Any, Dict, List, Optional

import pandas as pd
from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required
from common import _fetch_categorias_visiveis
from werkzeug.utils import secure_filename

import logging
_log = logging.getLogger(__name__)

from database import get_db_connection, _ensure_user_config
from settings import APP_VERSION
from common import _visao_where, _validar_categoria_subcategoria, _inserir_lancamento
from services import _apply_regras, _fingerprint, _parse_centavos, _centavos_to_reais, _safe_ymd, _normalizar_valor_por_categoria

bp = Blueprint("importacao", __name__)

BANCOS_ASSINATURAS = {
    'nubank': {
        'headers': ['Date', 'category', 'title', 'amount'],
        'mapa': {'date': 'data', 'title': 'descricao', 'amount': 'valor'},
        'logo': '💜 Nubank',
    },
    'inter': {
        'headers': ['Data Lançamento', 'Histórico', 'Valor'],
        'mapa': {'data lancamento': 'data', 'historico': 'descricao', 'valor': 'valor'},
        'logo': '🟠 Inter',
    },
    'itau': {
        'headers': ['Data', 'Descrição', 'Débito', 'Crédito'],
        'mapa': {'data': 'data', 'descrição': 'descricao', 'debito': 'debito', 'débito': 'debito', 'credito': 'credito', 'crédito': 'credito'},
        'logo': '🔵 Itaú',
    },
    # NOVO-BANCOS-001: Bradesco, Santander, C6 Bank e XP Investimentos (Alta Prioridade)
    'bradesco': {
        'headers': ['Data', 'Histórico', 'Docto.', 'Crédito (R$)', 'Débito (R$)', 'Saldo (R$)'],
        'mapa': {'data': 'data', 'histórico': 'descricao', 'historico': 'descricao', 'crédito (r$)': 'credito', 'débito (r$)': 'debito'},
        'logo': '🔴 Bradesco',
    },
    'bradesco_cc': {
        'headers': ['Data', 'Descrição', 'Valor'],
        'mapa': {'data': 'data', 'descrição': 'descricao', 'valor': 'valor'},
        'logo': '🔴 Bradesco (CC)',
    },
    'santander': {
        'headers': ['Data', 'Dependência Origem', 'Histórico', 'Data do Balancete', 'Número do documento', 'Valor'],
        'mapa': {'data': 'data', 'histórico': 'descricao', 'historico': 'descricao', 'valor': 'valor'},
        'logo': '🔴 Santander',
    },
    'santander_cc': {
        'headers': ['Data', 'Descrição', 'Parcelas', 'Valor'],
        'mapa': {'data': 'data', 'descrição': 'descricao', 'valor': 'valor'},
        'logo': '🔴 Santander (CC)',
    },
    'c6': {
        'headers': ['Data lançamento', 'Descrição', 'Valor'],
        'mapa': {'data lançamento': 'data', 'data lancamento': 'data', 'descrição': 'descricao', 'descricao': 'descricao', 'valor': 'valor'},
        'logo': '⚫ C6 Bank',
    },
    'c6_cc': {
        'headers': ['Data Compra', 'Estabelecimento', 'Valor (R$)'],
        'mapa': {'data compra': 'data', 'estabelecimento': 'descricao', 'valor (r$)': 'valor'},
        'logo': '⚫ C6 Bank (CC)',
    },
    'xp': {
        'headers': ['Data', 'Movimentação', 'Valor', 'Saldo'],
        'mapa': {'data': 'data', 'movimentação': 'descricao', 'movimentacao': 'descricao', 'valor': 'valor'},
        'logo': '🟤 XP Investimentos',
    },
    'xp_cc': {
        'headers': ['Data da Transação', 'Descrição', 'Valor (R$)'],
        'mapa': {'data da transação': 'data', 'data da transacao': 'data', 'descrição': 'descricao', 'valor (r$)': 'valor'},
        'logo': '🟤 XP (CC)',
    },
}

def _detectar_banco(headers: list) -> tuple[str, dict]:
    # BUG-BANCO-001 FIX: Retornava o PRIMEIRO banco com >=75%, não o de MAIOR confiança.
    # Agora coleta todos os candidatos e retorna o melhor match.
    headers_lower = [str(h).strip().lower() for h in headers]
    melhor = None
    melhor_confianca = 0.0
    for _, cfg in BANCOS_ASSINATURAS.items():
        assinatura = [h.lower() for h in cfg['headers']]
        match = sum(1 for h in assinatura if h in headers_lower)
        confianca = (match / len(assinatura)) if assinatura else 0.0
        if confianca >= 0.75 and confianca > melhor_confianca:
            melhor_confianca = confianca
            melhor = cfg
    if melhor:
        return (melhor['logo'], melhor['mapa'])
    return ('❓ Banco não identificado', {})


def _decode_upload(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "latin1", "cp1252"):
        try: return data.decode(enc)
        except Exception: continue
    return data.decode("utf-8", "ignore")


def _parse_ofx_upload(text: str) -> List[Dict[str, Any]]:
    out = []
    blocks = re.findall(r"<STMTTRN>(.*?)</STMTTRN>", text.replace("\r", ""), flags=re.I | re.S)
    for b in blocks:
        m_dt = re.search(r"<DTPOSTED>([^<\n]+)", b, flags=re.I)
        m_amt = re.search(r"<TRNAMT>([^<\n]+)", b, flags=re.I)
        if not m_dt or not m_amt: continue
        
        dt8 = "".join(ch for ch in (m_dt.group(1) or "").strip() if ch.isdigit())[:8]
        if len(dt8) != 8: continue
        
        amt = _parse_centavos((m_amt.group(1) or "").strip())
        
        # FIX PERF-001: Busca feita apenas uma vez, melhorando a performance em arquivos gigantes
        m_name = re.search(r"<NAME>([^<\n]+)", b, flags=re.I)
        m_memo = re.search(r"<MEMO>([^<\n]+)", b, flags=re.I)
        
        name = m_name.group(1) if m_name else ""
        memo = m_memo.group(1) if m_memo else ""
        
        out.append({
            "data": f"{dt8[0:4]}-{dt8[4:6]}-{dt8[6:8]}", 
            "descricao": (name.strip() or memo.strip() or "Transação").strip(), 
            "cliente_fornecedor": name.strip() or None, 
            "valor": amt
        })
    return out


def _tmp_upload_dir() -> str:
    """Diretório temporário para uploads (CSV) do fluxo de importação."""
    base = getattr(current_app, 'instance_path', None) or tempfile.gettempdir()
    path = os.path.join(base, "minhas_financas_uploads")
    os.makedirs(path, exist_ok=True)
    return path


def _cleanup_tmp_uploads(path: str, max_age_hours: int = 24, max_files: int = 50) -> None:
    """Remove uploads temporários antigos para evitar acúmulo em disco."""
    try:
        if not os.path.isdir(path):
            return
        now = datetime.now().timestamp()
        files = []
        for fn in os.listdir(path):
            fp = os.path.join(path, fn)
            if not os.path.isfile(fp):
                continue
            try:
                st = os.stat(fp)
                files.append((fp, st.st_mtime))
            except Exception as _e:
                _log.warning('[importacao] Erro silenciado (linha ~83): %s', _e)  # auto-logged
                continue

        # 1) apaga por idade
        cutoff = now - (max_age_hours * 3600)
        for fp, mtime in list(files):
            if mtime < cutoff:
                try:
                    os.remove(fp)
                except Exception as _e:
                    _log.warning('[importacao] Erro silenciado (linha ~92): %s', _e)  # auto-logged
                    pass

        # 2) se ainda tiver muitos arquivos, mantém os mais recentes
        files = [(fp, mtime) for fp, mtime in files if os.path.exists(fp)]
        if len(files) > max_files:
            files.sort(key=lambda x: x[1], reverse=True)
            for fp, _ in files[max_files:]:
                try:
                    os.remove(fp)
                except Exception as _e:
                    _log.warning('[importacao] Erro silenciado (linha ~102): %s', _e)  # auto-logged
                    pass
    except Exception as _e:
        _log.warning('[importacao] Erro silenciado (linha ~104): %s', _e)  # auto-logged
        return


def _read_csv_dataframe(text: str) -> pd.DataFrame:
    import io, csv
    try: delim = csv.Sniffer().sniff(text[:5000], delimiters=";,|\t").delimiter
    except Exception: delim = ","
    try: df = pd.read_csv(io.StringIO(text), sep=delim, engine="python")
    except Exception: df = pd.read_csv(io.StringIO(text), engine="python")
    df.columns = [str(c).strip() for c in df.columns]
    return df


def _suggest_csv_mapping(df: pd.DataFrame) -> Dict[str, Optional[str]]:
    banco, mapa = _detectar_banco(list(df.columns))
    cols_l = {str(c).lower(): str(c) for c in df.columns}
    def pick(*cands):
        for cand in cands:
            for k, orig in cols_l.items():
                if cand in k: return orig
        return None
    sugestao = {
        "data": pick("data", "date", "dt"),
        "descricao": pick("descr", "hist", "memo", "desc", "lan", "name"),
        "valor": pick("valor", "amount", "vl", "value", "montante"),
        "credito": pick("cred", "credito", "entrada"),
        "debito": pick("deb", "debito", "saida"),
        "fornecedor": pick("fornec", "favore", "cliente", "benef", "payee", "pessoa"),
        "banco_detectado": banco,
    }
    for header, destino in mapa.items():
        alvo = next((orig for k, orig in cols_l.items() if header in k), None)
        if destino == 'data' and alvo and not sugestao.get('data'):
            sugestao['data'] = alvo
        elif destino == 'descricao' and alvo and not sugestao.get('descricao'):
            sugestao['descricao'] = alvo
        elif destino == 'valor' and alvo and not sugestao.get('valor'):
            sugestao['valor'] = alvo
        elif destino == 'credito' and alvo and not sugestao.get('credito'):
            sugestao['credito'] = alvo
        elif destino == 'debito' and alvo and not sugestao.get('debito'):
            sugestao['debito'] = alvo
    return sugestao


def _coerce_money(x: Any) -> Optional[int]:
    if x is None:
        return None
    try:
        if isinstance(x, (int, float)):
            return _parse_centavos(x)
        s = str(x).strip().replace("R$", "").replace("$", "").replace(" ", "")
        if not s:
            return None
        return _parse_centavos(s)
    except Exception as _e:
        _log.warning('[importacao] Erro silenciado (linha ~145): %s', _e)  # auto-logged
        return None


def _criar_importacao_e_itens(conn: sqlite3.Connection, uid: int, filename: str, tipo_arq: str, meio_pagamento: str, itens: List[Dict[str, Any]], aplicar_regras: int) -> int:
    cur = conn.execute("INSERT INTO importacoes (usuario_id, nome_arquivo, tipo_arquivo, meio_pagamento, status) VALUES (?, ?, ?, ?, 'draft')", (uid, filename, tipo_arq, meio_pagamento))
    import_id = int(cur.lastrowid)
    fps_lanc = {r["fingerprint"] for r in conn.execute("SELECT fingerprint FROM lancamentos WHERE usuario_id = ? AND fingerprint IS NOT NULL AND fingerprint <> ''", (uid,)).fetchall()}
    fps_ext = {r["fingerprint"] for r in conn.execute("SELECT fingerprint FROM extrato_itens WHERE usuario_id = ?", (uid,)).fetchall()}

    from services_v21_additions import sugerir_categoria_alta_confianca

    novos, dups = 0, 0
    for it in itens:
        dt, desc, forn, val = _safe_ymd(it.get("data") or ""), str(it.get("descricao") or "").strip(), str(it.get("cliente_fornecedor") or "").strip() or None, int(it.get("valor") or 0)
        fp = _fingerprint(uid, meio_pagamento, dt, val, desc)
        duplicado = 1 if (fp in fps_lanc or fp in fps_ext) else 0
        rid, cat_id, sub_id = _apply_regras(conn, uid, desc, forn) if aplicar_regras and not duplicado else (None, None, None)
        if not cat_id and not duplicado:
            try:
                sug = sugerir_categoria_alta_confianca(conn, uid, ' '.join([p for p in [desc, forn] if p]), abs(int(val or 0)), limiar=0.92, meio_pagamento=meio_pagamento)
                if sug and sug.get('id_categoria'):
                    cat_id = sug.get('id_categoria')
                    sub_id = sug.get('id_subcategoria')
            except Exception as _e:
                _log.warning('[importacao] sugestao inicial por feedback/historico: %s', _e)
        cat_id, sub_id = _validar_categoria_subcategoria(conn, uid, cat_id, sub_id)
        try:
            conn.execute("INSERT INTO extrato_itens (usuario_id, importacao_id, data, descricao, cliente_fornecedor, valor, fingerprint, duplicado, id_categoria, id_subcategoria) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (uid, import_id, dt, desc, forn, int(val), fp, duplicado, cat_id, sub_id))
            fps_ext.add(fp)
            if duplicado: dups += 1
            else: novos += 1
        except sqlite3.IntegrityError: dups += 1
    conn.execute("UPDATE importacoes SET itens_total = ?, itens_novos = ?, itens_duplicados = ? WHERE id = ? AND usuario_id = ?", (len(itens), novos, dups, import_id, uid))
    conn.commit()
    return import_id


def _aplicar_categorizacao_ia_pendentes(conn: sqlite3.Connection, uid: int, importacao_id: int, meio_pagamento: str = "") -> tuple[int, int]:
    from services_v21_additions import sugerir_categoria_alta_confianca

    rows = conn.execute(
        "SELECT id, descricao, cliente_fornecedor, valor FROM extrato_itens WHERE importacao_id = ? AND usuario_id = ? AND duplicado = 0 AND ignorado = 0 AND aplicado = 0 AND id_categoria IS NULL",
        (importacao_id, uid),
    ).fetchall()

    total_pendentes = len(rows)
    atualizados = 0
    for row in rows:
        desc = str(row["descricao"] or "").strip()
        forn = str(row["cliente_fornecedor"] or "").strip()
        texto_busca = " ".join([p for p in [desc, forn] if p]).strip()
        valor_abs = abs(int(row["valor"] or 0))
        if not texto_busca:
            continue
        try:
            sug = sugerir_categoria_alta_confianca(
                conn, uid, texto_busca, valor_abs, limiar=0.92, meio_pagamento=meio_pagamento
            )
        except Exception as _e:
            _log.warning('[importacao] categorizacao IA em lote item=%s: %s', row['id'], _e)
            continue

        if not sug or not sug.get('id_categoria'):
            continue

        cat_id, sub_id = _validar_categoria_subcategoria(
            conn, uid, sug.get('id_categoria'), sug.get('id_subcategoria')
        )
        if not cat_id:
            continue

        conn.execute(
            "UPDATE extrato_itens SET id_categoria = ?, id_subcategoria = ? WHERE id = ? AND usuario_id = ? AND id_categoria IS NULL",
            (cat_id, sub_id, int(row['id']), uid),
        )
        atualizados += 1

    if atualizados:
        conn.commit()
    return atualizados, total_pendentes


def _confirmar_importacao(conn: sqlite3.Connection, uid: int, import_id: int, cartao_pendente: int):
    from services_v21_additions import registrar_feedback_categorizacao, sugerir_contexto_operacional, registrar_feedback_operacional

    imp = conn.execute("SELECT * FROM importacoes WHERE id = ? AND usuario_id = ?", (import_id, uid)).fetchone()
    if not imp: return redirect(url_for("importacao.importar"))
    meio = str(imp["meio_pagamento"] or "")
    is_card = meio.startswith("cartao_")
    itens = conn.execute("SELECT * FROM extrato_itens WHERE importacao_id = ? AND usuario_id = ? AND duplicado = 0 AND ignorado = 0 AND aplicado = 0 ORDER BY date(data) ASC", (import_id, uid)).fetchall()
    
    importados = 0
    for it in itens:
        dt, desc, forn, val = _safe_ymd(it["data"]), str(it["descricao"] or "").strip(), str(it["cliente_fornecedor"] or "").strip() or None, int(it["valor"] or 0)
        cat_id = int(it["id_categoria"]) if it["id_categoria"] is not None else None
        sub_id = int(it["id_subcategoria"]) if it["id_subcategoria"] is not None else None
        cat_id, sub_id = _validar_categoria_subcategoria(conn, uid, cat_id, sub_id)
        realizado, data_pg = ("NAO", None) if is_card and cartao_pendente else ("SIM", dt)
        if cat_id: val = _normalizar_valor_por_categoria(conn, cat_id, int(val))
        feedback_operacional = None
        try:
            feedback_operacional = sugerir_contexto_operacional(conn, uid, ' '.join([p for p in [desc, forn] if p]).strip(), abs(int(val)), meio_atual=meio)
        except Exception as _e_feedback_oper:
            _log.debug('[importacao] sugestao operacional confirmar item=%s: %s', it['id'], _e_feedback_oper)
        
        lanc_id = _inserir_lancamento(conn, uid, int(val), desc, forn, cat_id, sub_id, meio, dt, None if is_card else dt, data_pg, realizado)
        try: conn.execute("UPDATE lancamentos SET fingerprint = ? WHERE id = ?", (_fingerprint(uid, meio, dt, int(val), desc), lanc_id))
        except Exception as _e: _log.warning("[importacao] fingerprint update lanc_id=%s: %s", lanc_id, _e)
        conn.execute("UPDATE extrato_itens SET aplicado = 1, lancamento_id = ? WHERE id = ? AND usuario_id = ?", (lanc_id, int(it["id"]), uid))
        if cat_id:
            try:
                registrar_feedback_categorizacao(
                    conn, uid, desc, meio, cat_id, sub_id,
                    fonte_sugestao='importacao_confirmada',
                    confianca_sugestao=0.93 if it["id_categoria"] is not None else 0.78,
                    canal='importacao',
                )
            except Exception as _e_feedback:
                _log.warning('[importacao] feedback confirmar item=%s: %s', it['id'], _e_feedback)
        try:
            registrar_feedback_operacional(
                conn, uid, ' '.join([p for p in [desc, forn] if p]).strip(),
                meio_aplicado=meio,
                periodicidade_aplicada='',
                debito_automatico_aplicado=False,
                transferencia_aplicada=False,
                sugestao=feedback_operacional,
                canal='importacao',
            )
        except Exception as _e_feedback_oper:
            _log.debug('[importacao] feedback operacional item=%s: %s', it['id'], _e_feedback_oper)
        importados += 1

    conn.execute("UPDATE importacoes SET itens_importados = ?, status = 'done' WHERE id = ? AND usuario_id = ?", (importados, import_id, uid))
    conn.commit()
    flash(f"Importação concluída: {importados} lançamento(s) criados.", "success")
    return redirect(url_for("lancamentos.lancamentos"))


@bp.route("/importar", methods=["GET", "POST"])
@login_required
def importar():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        if request.method == "POST":
            _cleanup_tmp_uploads(_tmp_upload_dir())
            acao = (request.form.get("acao") or "upload").strip()
            if acao == "upload":
                meio_pagamento = request.form.get("meio_pagamento")
                up = request.files.get("arquivo")
                if not meio_pagamento or not up or not up.filename:
                    flash("Dados inválidos para upload.", "warning")
                    return redirect(url_for("importacao.importar"))
                data_bytes = up.read()
                filename = up.filename
                txt = _decode_upload(data_bytes)
                
                if not (filename.lower().endswith(('.ofx', '.qfx')) or '<ofx' in txt.lower()):
                    token = uuid.uuid4().hex
                    path = os.path.join(_tmp_upload_dir(), f"{token}__{secure_filename(filename)}")
                    with open(path, "wb") as f: f.write(data_bytes)
                    mp = session.get('import_map', {}) or {}
                    mp[token] = {'uid': uid, 'filename': filename, 'meio_pagamento': meio_pagamento, 'aplicar_regras': 1 if request.form.get("aplicar_regras") else 0, 'importar_auto': 1 if request.form.get("importar_auto_criar") else 0, 'inverter': 1 if request.form.get("importar_inverter_sinal") else 0, 'cartao_pendente': 1 if request.form.get("importar_cartao_pendente") else 0}
                    if len(mp) > 5:
                        mp = {token: mp[token]}
                    session['import_map'] = mp
                    return redirect(url_for('importacao.importar_mapear', token=token))

                # NOVO-PROG-001 (v50): Aviso de progressive loading para OFX > 5 MB
                tamanho_bytes = len(data_bytes)
                ofx_grande = tamanho_bytes > 5 * 1024 * 1024  # 5 MB

                itens = _parse_ofx_upload(txt)
                if not itens:
                    flash('Não foi possível ler as transações do arquivo. Verifique o formato e tente novamente.', 'danger')
                    return redirect(url_for('importacao.importar'))

                if ofx_grande:
                    flash(
                        f'⚡ Arquivo grande detectado ({tamanho_bytes // (1024*1024):.1f} MB — {len(itens)} transações). '
                        'O processamento pode levar alguns segundos. Aguarde a confirmação.',
                        'warning'
                    )

                if request.form.get("importar_inverter_sinal"):
                    for it in itens: it['valor'] = -int(it.get('valor') or 0)
                import_id = _criar_importacao_e_itens(conn, uid, filename, 'OFX', meio_pagamento, itens, 1 if request.form.get("aplicar_regras") else 0)
                if request.form.get("importar_auto_criar"): return _confirmar_importacao(conn, uid, import_id, 1 if request.form.get("importar_cartao_pendente") else 0)
                return redirect(url_for('importacao.importar_revisar', importacao_id=import_id))
            
            elif acao == "delete":
                conn.execute("DELETE FROM importacoes WHERE id = ? AND usuario_id = ? AND status = 'draft'", (int(request.form.get("importacao_id") or 0), uid))
                conn.commit()
                return redirect(url_for("importacao.importar"))

        historico = [dict(r) for r in conn.execute("SELECT * FROM importacoes WHERE usuario_id = ? ORDER BY id DESC LIMIT 10", (uid,)).fetchall()]
        contas = [dict(r) for r in conn.execute("SELECT id, nome FROM contas WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()]
        cartoes = [dict(r) for r in conn.execute("SELECT id, nome FROM cartoes WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()]

        contas_map = {f"conta_{c['id']}": c["nome"] for c in contas}
        cartoes_map = {f"cartao_{c['id']}": c["nome"] for c in cartoes}
        for h in historico:
            mp = str(h.get('meio_pagamento') or '')
            if mp.startswith('conta_'):
                h['meio_nome'] = contas_map.get(mp) or 'Conta'
            elif mp.startswith('cartao_'):
                h['meio_nome'] = cartoes_map.get(mp) or 'Cartão'
            else:
                h['meio_nome'] = mp

        return render_template("importar.html", cfg=_ensure_user_config(conn, uid), importacao=None, itens_preview=[], historico=historico, contas=contas, cartoes=cartoes, app_version=APP_VERSION)


@bp.route("/importar/mapear", methods=["GET", "POST"])
@login_required
def importar_mapear():
    uid = int(current_user.id)
    token = (request.args.get("token") or request.form.get("token") or "").strip()
    meta = (session.get("import_map", {}) or {}).get(token)
    if not token or not meta or int(meta.get("uid") or 0) != uid: return redirect(url_for("importacao.importar"))

    filename = str(meta.get("filename") or "upload.csv")
    path = os.path.join(_tmp_upload_dir(), f"{token}__{secure_filename(filename)}")

    if request.method == "POST":
        if request.form.get("acao") == "cancel":
            if os.path.exists(path): os.remove(path)
            mp = session.get("import_map", {}) or {}
            if token in mp:
                mp.pop(token, None)
                session["import_map"] = mp
            return redirect(url_for("importacao.importar"))
        
        with open(path, "rb") as f: df = _read_csv_dataframe(_decode_upload(f.read()))
        col_data, col_desc, modo = request.form.get("col_data"), request.form.get("col_desc"), request.form.get("modo_valor")
        
        itens = []
        for _, r in df.iterrows():
            d = pd.to_datetime(r.get(col_data), dayfirst=True, errors="coerce")
            if pd.isna(d) or not str(r.get(col_desc) or "").strip(): continue
            val = _coerce_money(r.get(request.form.get("col_val"))) if modo == "valor" else (int(_coerce_money(r.get(request.form.get("col_cred"))) or 0) - int(_coerce_money(r.get(request.form.get("col_deb"))) or 0))
            if val is not None:
                itens.append({"data": d.strftime("%Y-%m-%d"), "descricao": str(r.get(col_desc)).strip(), "cliente_fornecedor": str(r.get(request.form.get("col_forn")) or "").strip() or None, "valor": -val if meta.get("inverter") else val})
        
        if os.path.exists(path): os.remove(path)
        mp = session.get("import_map", {}) or {}
        if token in mp:
            mp.pop(token, None)
            session["import_map"] = mp
        _cleanup_tmp_uploads(_tmp_upload_dir())
        
        with get_db_connection() as conn:
            import_id = _criar_importacao_e_itens(conn, uid, filename, "CSV", meta.get("meio_pagamento"), itens, meta.get("aplicar_regras"))
            if meta.get("importar_auto"): return _confirmar_importacao(conn, uid, import_id, meta.get("cartao_pendente"))
            return redirect(url_for("importacao.importar_revisar", importacao_id=import_id))

    with open(path, "rb") as f: df = _read_csv_dataframe(_decode_upload(f.read()))
    return render_template("importar_mapear.html", token=token, filename=filename, cols=list(df.columns), sugestao=_suggest_csv_mapping(df), preview_rows=df.head(12).fillna("").to_dict(orient="records"), app_version=APP_VERSION)



# ── Detecção de padrões na revisão de importação (Etapa 6) ──────────────────

_RE_PARCELADO = re.compile(
    r'\b(\d{1,2})[xX/]\s*(\d{1,2})\b'
    r'|parc(?:ela)?\s*(\d{1,2})\s*/\s*(\d{1,2})'
    r'|\b(\d{1,2})\s*de\s*(\d{1,2})\b'
    r'|\s(\d{2,2})[xX]\b'
    r'|\b(\d{1,2})\s*x\b',
    re.IGNORECASE,
)


def _normalizar_desc_recorrente(desc: str) -> str:
    d = (desc or '').upper().strip()
    d = re.sub(r'\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4}|\d{2}/\d{2}', '', d)
    d = re.sub(r'\b\d+[xX/]\d+\b|\bparc\w*\b', '', d, flags=re.IGNORECASE)
    d = re.sub(r'[^A-Z\s]', '', d)
    d = re.sub(r'\s+', ' ', d).strip()
    return d


def _detectar_padroes_itens(conn, uid: int, itens: List[Dict]) -> None:
    """Enriquece cada item com flags de padrão. Modifica a lista in-place.
    - _det_parcelado: str com padrão (ex: "3x12") ou None
    - _det_recorrente: bool — mesmo desc+valor aparece >= 2x no histórico
    Nunca altera campos já existentes (duplicado, ignorado, id_categoria).
    """
    if not itens:
        return

    # Parcelamentos
    for it in itens:
        desc = str(it.get('descricao') or '')
        m = _RE_PARCELADO.search(desc)
        if m:
            grupos = [g for g in m.groups() if g is not None]
            it['_det_parcelado'] = f"{grupos[0]}x{grupos[1]}" if len(grupos) >= 2 else (grupos[0] + 'x' if grupos else 'parcelado')
        else:
            it['_det_parcelado'] = None

    # Recorrentes — mesmo desc normalizada + mesmo valor absoluto >= 2x no banco
    try:
        valores_itens = list({int(round(abs(it.get('valor') or 0) * 100)) for it in itens if it.get('valor')})
        if valores_itens:
            placeholders = ','.join('?' * len(valores_itens))
            rows_existentes = conn.execute(
                f"SELECT descricao, valor FROM lancamentos "
                f"WHERE usuario_id=? AND ABS(valor) IN ({placeholders}) "
                f"GROUP BY descricao, valor HAVING COUNT(*) >= 2",
                (uid, *valores_itens),
            ).fetchall()
            recorrentes_conhecidos: set = set()
            for r in rows_existentes:
                norm = _normalizar_desc_recorrente(r['descricao'])
                val  = abs(int(r['valor'] or 0))
                if norm:
                    recorrentes_conhecidos.add((norm, val))
            for it in itens:
                norm = _normalizar_desc_recorrente(str(it.get('descricao') or ''))
                val  = int(round(abs(it.get('valor') or 0) * 100))
                it['_det_recorrente'] = bool(norm and (norm, val) in recorrentes_conhecidos)
        else:
            for it in itens:
                it['_det_recorrente'] = False
    except Exception as _e:
        _log.warning('[importacao] _detectar_padroes_itens recorrente: %s', _e)
        for it in itens:
            it.setdefault('_det_recorrente', False)



@bp.route("/importar/revisar/<int:importacao_id>", methods=["GET", "POST"])
@login_required
def importar_revisar(importacao_id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        imp = conn.execute("SELECT * FROM importacoes WHERE id = ? AND usuario_id = ?", (importacao_id, uid)).fetchone()
        if not imp: return redirect(url_for("importacao.importar"))

        contas_map = {f"conta_{c['id']}": c["nome"] for c in conn.execute("SELECT id, nome FROM contas WHERE usuario_id = ?", (uid,)).fetchall()}
        cartoes_map = {f"cartao_{c['id']}": c["nome"] for c in conn.execute("SELECT id, nome FROM cartoes WHERE usuario_id = ?", (uid,)).fetchall()}

        imp_dict = dict(imp)
        mp = str(imp_dict.get('meio_pagamento') or '')
        if mp.startswith('conta_'):
            imp_dict['meio_nome'] = contas_map.get(mp) or 'Conta'
        elif mp.startswith('cartao_'):
            imp_dict['meio_nome'] = cartoes_map.get(mp) or 'Cartão'
        else:
            imp_dict['meio_nome'] = mp
        
        if request.method == "POST":
            # FIX UX-004: Captura a página para devolver o usuário ao mesmo lugar após salvar
            page_str = request.form.get("page") or request.args.get("page") or 1
            per_page_str = request.form.get("per_page") or request.args.get("per_page") or 200
            acao = request.form.get("acao")
            
            if acao == "confirm": 
                return _confirmar_importacao(conn, uid, importacao_id, 1 if request.form.get("importar_cartao_pendente") else 0)
            if acao == "save_item":
                item_id = int(request.form.get("item_id") or 0)
                dt = _safe_ymd(request.form.get(f"data_{item_id}"))
                desc = (request.form.get(f"descricao_{item_id}") or "").strip()
                val = int(_coerce_money(request.form.get(f"valor_{item_id}")) or 0)
                cat_id = int(request.form.get(f"id_categoria_{item_id}")) if request.form.get(f"id_categoria_{item_id}") else None
                sub_id = int(request.form.get(f"id_subcategoria_{item_id}")) if request.form.get(f"id_subcategoria_{item_id}") else None
                cat_id, sub_id = _validar_categoria_subcategoria(conn, uid, cat_id, sub_id)
                conn.execute(
                    "UPDATE extrato_itens SET data=?, descricao=?, valor=?, id_categoria=?, id_subcategoria=?, ignorado=? WHERE id=? AND usuario_id=?",
                    (dt, desc, val, cat_id, sub_id, 1 if request.form.get(f"ignorado_{item_id}") else 0, item_id, uid),
                )
                conn.commit()
            elif acao == "apply_rules_missing":
                atualizados, total_pendentes = _aplicar_categorizacao_ia_pendentes(
                    conn, uid, importacao_id, imp_dict.get('meio_pagamento') or ''
                )
                if atualizados:
                    flash(f"IA aplicou {atualizados} categorização(ões) entre {total_pendentes} item(ns) pendente(s).", "success")
                else:
                    flash("A IA não encontrou novas categorizações seguras para aplicar neste lote.", "info")
            
            # Repassa o parâmetro da página de volta
            return redirect(url_for("importacao.importar_revisar", importacao_id=importacao_id, page=page_str, per_page=per_page_str))

        try:
            page = max(1, int(request.args.get("page") or 1))
        except (TypeError, ValueError):
            page = 1
        try:
            per_page = int(request.args.get("per_page") or 200)
        except (TypeError, ValueError):
            per_page = 200
        if per_page not in (100, 200, 500):
            per_page = 200
        total = int(conn.execute("SELECT COUNT(1) AS n FROM extrato_itens WHERE importacao_id = ? AND usuario_id = ?", (importacao_id, uid)).fetchone()["n"] or 0)
        total_pages = max(1, (total + per_page - 1) // per_page)
        if page > total_pages:
            page = total_pages
        itens_rows = conn.execute("SELECT e.*, c.nome AS cat_nome, s.nome AS sub_nome FROM extrato_itens e LEFT JOIN categorias c ON c.id = e.id_categoria LEFT JOIN subcategorias s ON s.id = e.id_subcategoria WHERE e.importacao_id = ? AND e.usuario_id = ? ORDER BY e.duplicado DESC, e.ignorado DESC, date(e.data) DESC LIMIT ? OFFSET ?", (importacao_id, uid, per_page, (page - 1) * per_page)).fetchall()
        itens = [dict(r) for r in itens_rows]
        for it in itens:
            it["valor"] = _centavos_to_reais(it.get("valor"), 0.0)

        from services_v21_additions import sugerir_categoria_alta_confianca, sugerir_contexto_operacional, construir_meta_sugestao
        for it in itens:
            if not it.get("ignorado") and not it.get("duplicado"):
                if it.get("id_categoria") is None:
                    try:
                        sug = sugerir_categoria_alta_confianca(
                            conn, uid,
                            it.get("descricao", ""),
                            int(abs((it.get("valor") or 0) * 100))
                        )
                        if sug:
                            it["_sug_cat_id"] = sug.get("id_categoria")
                            it["_sug_cat_nome"] = sug.get("nome_categoria")
                            it["_sug_sub_id"] = sug.get("id_subcategoria")
                            it["_sug_confianca"] = sug.get("confianca", 0.0)
                            it["_sug_convergencia"] = sug.get("convergencia_categoria", 0.0)
                            it["_sug_evidencias"] = sug.get("evidencias_categoria", 0)
                            it["_auto_aprovavel"] = sug.get("auto_aprovavel", False)
                            it["_meta_categoria"] = construir_meta_sugestao(sug, {}).get('meta_categoria', {})
                    except Exception as _e:
                        _log.warning('[importacao] Erro silenciado (linha ~375): %s', _e)  # auto-logged
                        pass
                try:
                    op = sugerir_contexto_operacional(conn, uid, it.get("descricao", ""), int(abs((it.get("valor") or 0) * 100)), meio_atual=imp_dict.get('meio_pagamento') or '')
                    if op:
                        it['_op_meio_sugerido'] = op.get('meio_pagamento_sugerido')
                        it['_op_meio_nome'] = op.get('meio_nome_sugerido')
                        it['_op_periodicidade'] = op.get('periodicidade_recorrencia') or ''
                        it['_op_debito_automatico'] = bool(op.get('debito_automatico'))
                        it['_op_transferencia'] = bool(op.get('possivel_transferencia'))
                        it['_op_origem_nome'] = op.get('conta_origem_nome')
                        it['_op_destino_nome'] = op.get('conta_destino_nome')
                        it['_op_confianca'] = op.get('confianca_operacional') or 0.0
                        it['_op_convergencia'] = op.get('convergencia_operacional') or 0.0
                        it['_op_evidencias'] = op.get('evidencias_operacionais') or 0
                        it['_meta_operacional'] = construir_meta_sugestao({}, op).get('meta_operacional', {})
                except Exception as _e:
                    _log.warning('[importacao] contexto operacional: %s', _e)

        categorias = _fetch_categorias_visiveis(conn, uid)
        
        _detectar_padroes_itens(conn, uid, itens)

        pagination_base_qs = urlencode({"per_page": per_page})
        return render_template("importar_revisar.html", cfg=_ensure_user_config(conn, uid), importacao=imp_dict, itens=itens, categorias=[dict(c) for c in categorias], page=page, per_page=per_page, total=total, total_pages=total_pages, pagination_base_qs=pagination_base_qs, stats=dict(conn.execute("SELECT SUM(CASE WHEN duplicado=1 THEN 1 ELSE 0 END) AS dups, SUM(CASE WHEN ignorado=1 THEN 1 ELSE 0 END) AS ign, SUM(CASE WHEN duplicado=0 AND ignorado=0 AND aplicado=0 THEN 1 ELSE 0 END) AS pend, SUM(CASE WHEN duplicado=0 AND ignorado=0 AND aplicado=0 AND id_categoria IS NULL THEN 1 ELSE 0 END) AS semcat FROM extrato_itens WHERE importacao_id = ? AND usuario_id = ?", (importacao_id, uid)).fetchone()), app_version=APP_VERSION)