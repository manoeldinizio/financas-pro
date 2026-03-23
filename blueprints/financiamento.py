"""
blueprints/financiamento.py
Controle de financiamentos SAC/Price — integração completa:
  • Cadastrar financiamento → lança o valor financiado no patrimônio (passivo)
  • Registrar pagamento     → cria lançamento de despesa + atualiza parcela paga
  • Simulador em tempo real → /api/financiamento/tabela (GET por JS)
"""
from __future__ import annotations

import logging
_log = logging.getLogger(__name__)

from datetime import date, datetime
from typing import Any, Dict, List, Optional

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection, ensure_defensive_schema_compatibility
from settings import APP_VERSION
from services import _parse_centavos, _centavos_to_reais, _parse_float
from common import _inserir_lancamento, _lancamentos_sql_ctx, _fetch_categorias_visiveis
from implantacao_snapshots import table_cols

bp = Blueprint("financiamento", __name__)


def _normalizar_status(status: str | None) -> str:
    raw = str(status or "EM_ANDAMENTO").strip().upper()
    validos = {"EM_ANDAMENTO", "PAUSADO", "QUITADO"}
    return raw if raw in validos else "EM_ANDAMENTO"


def _label_status(status: str) -> str:
    return {"EM_ANDAMENTO": "Em andamento", "PAUSADO": "Pausado", "QUITADO": "Quitado"}.get(_normalizar_status(status), "Em andamento")


# ── Schema ───────────────────────────────────────────────────────────────────

def _ensure_table(conn) -> None:
    ensure_defensive_schema_compatibility(conn)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS financiamentos (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id      INTEGER NOT NULL,
            nome            TEXT    NOT NULL,
            pv              INTEGER NOT NULL DEFAULT 0,
            taxa_mes        REAL    NOT NULL DEFAULT 0,
            prazo           INTEGER NOT NULL DEFAULT 12,
            sistema         TEXT    NOT NULL DEFAULT 'PRICE',
            data_inicio     TEXT    NOT NULL,
            id_categoria    INTEGER,
            id_conta        INTEGER,
            parcelas_pagas  INTEGER NOT NULL DEFAULT 0,
            ativo           INTEGER NOT NULL DEFAULT 1,
            created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
        )
    """)
    for col, typedef in [
        ("id_conta", "INTEGER"),
        ("parcelas_pagas", "INTEGER NOT NULL DEFAULT 0"),
        ("valor_total", "INTEGER NOT NULL DEFAULT 0"),
        ("valor_entrada", "INTEGER NOT NULL DEFAULT 0"),
        ("id_patrimonio_bem", "INTEGER"),
        ("id_patrimonio_divida", "INTEGER"),
        ("status", "TEXT NOT NULL DEFAULT 'EM_ANDAMENTO'"),
    ]:
        try:
            cols = table_cols(conn, 'financiamentos', contexto='financiamento:ensure_table')
            if col not in cols:
                conn.execute(f"ALTER TABLE financiamentos ADD COLUMN {col} {typedef}")
        except Exception:
            pass
    try:
        conn.execute("UPDATE financiamentos SET status='EM_ANDAMENTO' WHERE status IS NULL OR TRIM(status)=''")
    except Exception:
        pass
    conn.commit()


# ── Cálculos ─────────────────────────────────────────────────────────────────

def _tabela_price(pv: float, taxa_mes: float, n: int) -> List[Dict]:
    if n <= 0: return []
    if taxa_mes <= 0:
        amort = pv / n; saldo = pv; rows = []
        for i in range(1, n+1):
            saldo = max(0.0, saldo - amort)
            rows.append({"parcela":i,"prestacao":round(amort,2),"juros":0.0,"amortizacao":round(amort,2),"saldo":round(saldo,2)})
        return rows
    r = taxa_mes / 100.0
    pmt = pv * (r*(1+r)**n) / ((1+r)**n - 1)
    saldo = pv; rows = []
    for i in range(1, n+1):
        juros = saldo * r; amort = pmt - juros; saldo = max(0.0, saldo - amort)
        rows.append({"parcela":i,"prestacao":round(pmt,2),"juros":round(juros,2),"amortizacao":round(amort,2),"saldo":round(saldo,2)})
    return rows


def _tabela_sac(pv: float, taxa_mes: float, n: int) -> List[Dict]:
    if n <= 0: return []
    amort = pv / n; r = taxa_mes / 100.0; saldo = pv; rows = []
    for i in range(1, n+1):
        juros = saldo * r; pmt = amort + juros; saldo = max(0.0, saldo - amort)
        rows.append({"parcela":i,"prestacao":round(pmt,2),"juros":round(juros,2),"amortizacao":round(amort,2),"saldo":round(saldo,2)})
    return rows


def _parcelas_decorridas(data_inicio: str) -> int:
    try:
        inicio = datetime.strptime(data_inicio[:10], "%Y-%m-%d").date()
        hoje   = date.today()
        return max(0, (hoje.year - inicio.year)*12 + (hoje.month - inicio.month))
    except Exception:
        return 0


def _enrich(row: Any) -> Dict:
    d = dict(row)
    pv      = _centavos_to_reais(d.get("pv"), 0.0)
    taxa    = float(d.get("taxa_mes") or 0)
    prazo   = int(d.get("prazo") or 1)
    sistema = (d.get("sistema") or "PRICE").upper()
    data_i  = d.get("data_inicio") or date.today().isoformat()
    pagas   = int(d.get("parcelas_pagas") or 0)

    tabela = _tabela_price(pv, taxa, prazo) if sistema == "PRICE" else _tabela_sac(pv, taxa, prazo)

    # Usa parcelas_pagas (registradas pelo usuário) ou calcula pela data
    parcela_atual  = max(pagas, min(_parcelas_decorridas(data_i), prazo))
    total_pago     = sum(r["prestacao"] for r in tabela)
    total_juros    = sum(r["juros"]     for r in tabela)
    saldo_devedor  = tabela[parcela_atual]["saldo"]      if parcela_atual < len(tabela) else 0.0
    prestacao_atual= tabela[parcela_atual]["prestacao"]  if parcela_atual < len(tabela) else 0.0

    d["pv"]              = pv
    d["valor_total"]     = _centavos_to_reais(d.get("valor_total") or d.get("pv"), 0.0)
    d["valor_entrada"]   = _centavos_to_reais(d.get("valor_entrada"), 0.0)
    d["taxa_mes"]        = taxa
    d["parcela_atual"]   = parcela_atual
    d["parcelas_total"]  = prazo
    d["saldo_devedor"]   = saldo_devedor
    d["prestacao_atual"] = prestacao_atual
    d["total_pago"]      = total_pago
    d["total_juros"]     = total_juros
    status = _normalizar_status(d.get("status") or "EM_ANDAMENTO")
    if parcela_atual >= prazo:
        status = "QUITADO"
    d["status"] = status
    d["status_label"] = _label_status(status)
    d["integrado_patrimonio"] = bool(d.get("id_patrimonio_bem") or d.get("id_patrimonio_divida"))
    d["pode_excluir"] = int(d.get("parcelas_pagas") or 0) <= 0
    d["motivo_bloqueio_exclusao"] = None if d["pode_excluir"] else "Já existem prestações registradas; use Arquivar para preservar o histórico."
    return d



def _saldo_devedor_cents(pv_cent: int, taxa_mes: float, prazo: int, parcelas_pagas: int, sistema: str) -> int:
    pv_reais = _centavos_to_reais(pv_cent, 0.0)
    tabela = _tabela_price(pv_reais, taxa_mes, prazo) if (sistema or "PRICE").upper() == "PRICE" else _tabela_sac(pv_reais, taxa_mes, prazo)
    idx = max(0, min(int(parcelas_pagas or 0), int(prazo or 0)))
    if idx < len(tabela):
        return int(round(float(tabela[idx]["saldo"]) * 100))
    return 0


def _delete_patrimonio_item(conn, uid: int, pid: Optional[int]) -> None:
    if pid:
        conn.execute("DELETE FROM patrimonio WHERE id=? AND usuario_id=?", (int(pid), uid))


def _remover_lancamentos_iniciais_financiamento(conn, uid: int, row: Any) -> None:
    nome = str(row["nome"] or "").strip()
    data_inicio = str(row["data_inicio"] or "")[:10]
    valor_total = int(row["valor_total"] or 0)
    valor_entrada = int(row["valor_entrada"] or 0)
    if nome and data_inicio and valor_total > 0:
        conn.execute(
            "DELETE FROM lancamentos WHERE usuario_id=? AND descricao=? AND valor=? AND data_competencia=?",
            (uid, f"Bem financiado: {nome}", valor_total, data_inicio),
        )
    if nome and data_inicio and valor_entrada > 0:
        conn.execute(
            "DELETE FROM lancamentos WHERE usuario_id=? AND descricao=? AND valor=? AND data_competencia=?",
            (uid, f"Entrada financiamento: {nome}", -abs(valor_entrada), data_inicio),
        )


def _remover_lancamentos_pendentes_financiamento(conn, uid: int, fid: int) -> bool:
    _, lanc_expr = _lancamentos_sql_ctx(conn, "financiamento:excluir")
    rows = conn.execute(
        f"SELECT id, COALESCE({lanc_expr['realizado']}, 'SIM') AS realizado FROM lancamentos WHERE usuario_id=? AND COALESCE({lanc_expr['tags']}, '') LIKE ?",
        (uid, f"%implantacao-financiamento:{fid}:%"),
    ).fetchall()
    for r in rows:
        if str(r["realizado"] or "SIM").upper() == "SIM":
            return False
    for r in rows:
        conn.execute("DELETE FROM lancamentos WHERE id=? AND usuario_id=?", (int(r["id"]), uid))
    return True


def _upsert_patrimonio_financiamento(conn, uid: int, nome: str, valor_total: int, saldo_devedor: int,
                                     bem_id: Optional[int] = None, divida_id: Optional[int] = None) -> tuple[Optional[int], Optional[int]]:
    hoje = date.today().isoformat()
    if valor_total > 0:
        if bem_id:
            conn.execute(
                "UPDATE patrimonio SET descricao=?, instituicao=?, valor=?, data_atualizacao=? WHERE id=? AND usuario_id=?",
                (f"Bem financiado: {nome}", "Financiamento", valor_total, hoje, bem_id, uid),
            )
        else:
            cur = conn.execute(
                "INSERT INTO patrimonio (tipo, descricao, instituicao, valor, acumulado, classe_investimento, saldo_devedor, data_atualizacao, prazo_projeto, ano_alvo, usuario_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("bem", f"Bem financiado: {nome}", "Financiamento", valor_total, 0, None, 0, hoje, None, None, uid),
            )
            bem_id = cur.lastrowid
    if divida_id:
        conn.execute(
            "UPDATE patrimonio SET descricao=?, instituicao=?, saldo_devedor=?, data_atualizacao=? WHERE id=? AND usuario_id=?",
            (f"Saldo devedor: {nome}", "Financiamento", max(0, saldo_devedor), hoje, divida_id, uid),
        )
    else:
        cur = conn.execute(
            "INSERT INTO patrimonio (tipo, descricao, instituicao, valor, acumulado, classe_investimento, saldo_devedor, data_atualizacao, prazo_projeto, ano_alvo, usuario_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("divida", f"Saldo devedor: {nome}", "Financiamento", 0, 0, None, max(0, saldo_devedor), hoje, None, None, uid),
        )
        divida_id = cur.lastrowid
    return bem_id, divida_id


# ── Rotas ─────────────────────────────────────────────────────────────────────

@bp.route("/financiamentos", methods=["GET", "POST"])
@login_required
def financiamentos():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _ensure_table(conn)

        if request.method == "POST":
            acao = request.form.get("acao", "add")

            if acao == "add":
                nome          = (request.form.get("nome") or "").strip()
                valor_total   = _parse_centavos(request.form.get("valor_total",   "0"))
                valor_entrada = _parse_centavos(request.form.get("valor_entrada", "0"))
                taxa_mes      = _parse_float(request.form.get("taxa_juros_mes") or 0)
                prazo         = int(request.form.get("prazo_meses") or 0)
                sistema       = (request.form.get("sistema") or "PRICE").upper()
                data_inicio   = request.form.get("data_inicio") or date.today().isoformat()
                id_cat        = request.form.get("id_categoria") or None
                id_conta_raw  = request.form.get("id_conta") or None
                id_conta      = int(id_conta_raw) if id_conta_raw else None
                status        = _normalizar_status(request.form.get("status"))
                pv            = max(0, valor_total - valor_entrada)

                if not nome:
                    flash("Informe uma descrição.", "danger")
                elif pv <= 0:
                    flash("O valor financiado precisa ser maior que zero.", "danger")
                elif prazo < 1:
                    flash("Prazo mínimo de 1 mês.", "danger")
                else:
                    # Lança entrada do bem adquirido no patrimônio (ativo)
                    if valor_total > 0:
                        meio = f"conta_{id_conta}" if id_conta else "financiamento"
                        _inserir_lancamento(
                            conn, uid, int(valor_total), f"Bem financiado: {nome}", None,
                            int(id_cat) if id_cat else None, None, meio, data_inicio, None, data_inicio, "SIM", 0
                        )
                        # Lança saída da entrada paga
                        if valor_entrada > 0:
                            _inserir_lancamento(
                                conn, uid, -abs(int(valor_entrada)), f"Entrada financiamento: {nome}", None,
                                int(id_cat) if id_cat else None, None, meio, data_inicio, data_inicio, data_inicio, "SIM", 0
                            )
                    cur_fin = conn.execute(
                        "INSERT INTO financiamentos (usuario_id,nome,pv,taxa_mes,prazo,sistema,data_inicio,id_categoria,id_conta,valor_total,valor_entrada,status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (uid,nome,pv,taxa_mes,prazo,sistema,data_inicio,id_cat,id_conta,valor_total,valor_entrada,status),
                    )
                    bem_id, divida_id = _upsert_patrimonio_financiamento(conn, uid, nome, valor_total, pv)
                    conn.execute(
                        "UPDATE financiamentos SET id_patrimonio_bem=?, id_patrimonio_divida=? WHERE id=? AND usuario_id=?",
                        (bem_id, divida_id, cur_fin.lastrowid, uid),
                    )
                    conn.commit()
                    flash(f'Financiamento "{nome}" cadastrado e integrado ao patrimônio! 🏦', "success")

            elif acao == "del":
                fid = request.form.get("id")
                conn.execute("UPDATE financiamentos SET ativo=0 WHERE id=? AND usuario_id=?", (fid, uid))
                conn.commit()
                flash("Financiamento arquivado.", "info")

            elif acao == "editar":
                fid = request.form.get("id")
                atual = conn.execute("SELECT * FROM financiamentos WHERE id=? AND usuario_id=?", (fid, uid)).fetchone()
                if not atual:
                    flash("Financiamento não encontrado.", "danger")
                else:
                    nome = (request.form.get("nome") or "").strip()
                    valor_total = _parse_centavos(request.form.get("valor_total", "0"))
                    valor_entrada = _parse_centavos(request.form.get("valor_entrada", "0"))
                    taxa_mes = _parse_float(request.form.get("taxa_juros_mes") or 0)
                    prazo = int(request.form.get("prazo_meses") or 0)
                    sistema = (request.form.get("sistema") or "PRICE").upper()
                    data_inicio = request.form.get("data_inicio") or (atual["data_inicio"] or date.today().isoformat())
                    id_cat = request.form.get("id_categoria") or None
                    id_conta_raw = request.form.get("id_conta") or None
                    id_conta = int(id_conta_raw) if id_conta_raw else None
                    status = _normalizar_status(request.form.get("status"))
                    pv = max(0, valor_total - valor_entrada)
                    parcelas_pagas = int(atual["parcelas_pagas"] or 0)

                    if not nome:
                        flash("Informe uma descrição.", "danger")
                    elif pv <= 0:
                        flash("O valor financiado precisa ser maior que zero.", "danger")
                    elif prazo < 1:
                        flash("Prazo mínimo de 1 mês.", "danger")
                    elif prazo < parcelas_pagas:
                        flash("O prazo não pode ser menor que a quantidade de prestações já registradas.", "warning")
                    else:
                        status_final = "QUITADO" if parcelas_pagas >= prazo else status
                        conn.execute(
                            "UPDATE financiamentos SET nome=?, pv=?, taxa_mes=?, prazo=?, sistema=?, data_inicio=?, id_categoria=?, id_conta=?, valor_total=?, valor_entrada=?, status=? WHERE id=? AND usuario_id=?",
                            (nome, pv, taxa_mes, prazo, sistema, data_inicio, id_cat, id_conta, valor_total, valor_entrada, status_final, fid, uid),
                        )
                        saldo_cents = _saldo_devedor_cents(pv, taxa_mes, prazo, parcelas_pagas, sistema)
                        bem_id, divida_id = _upsert_patrimonio_financiamento(
                            conn, uid, nome, valor_total, saldo_cents,
                            atual["id_patrimonio_bem"] if "id_patrimonio_bem" in atual.keys() else None,
                            atual["id_patrimonio_divida"] if "id_patrimonio_divida" in atual.keys() else None,
                        )
                        conn.execute(
                            "UPDATE financiamentos SET id_patrimonio_bem=?, id_patrimonio_divida=? WHERE id=? AND usuario_id=?",
                            (bem_id, divida_id, fid, uid),
                        )
                        conn.commit()
                        flash("Financiamento atualizado.", "success")

            elif acao == "excluir":
                fid = int(request.form.get("id") or 0)
                row = conn.execute("SELECT * FROM financiamentos WHERE id=? AND usuario_id=?", (fid, uid)).fetchone()
                if not row:
                    flash("Financiamento não encontrado.", "danger")
                elif int(row["parcelas_pagas"] or 0) > 0:
                    flash("Este financiamento já tem prestações registradas e só pode ser arquivado.", "warning")
                elif not _remover_lancamentos_pendentes_financiamento(conn, uid, fid):
                    flash("Existem lançamentos vinculados já realizados; use Arquivar para preservar o histórico.", "warning")
                else:
                    _remover_lancamentos_iniciais_financiamento(conn, uid, row)
                    _delete_patrimonio_item(conn, uid, row["id_patrimonio_bem"] if "id_patrimonio_bem" in row.keys() else None)
                    _delete_patrimonio_item(conn, uid, row["id_patrimonio_divida"] if "id_patrimonio_divida" in row.keys() else None)
                    conn.execute("DELETE FROM financiamentos WHERE id=? AND usuario_id=?", (fid, uid))
                    conn.commit()
                    flash("Financiamento excluído com sucesso.", "success")

            elif acao == "pagar":
                # Registra pagamento de 1 prestação e lança nos lançamentos
                fid = request.form.get("id")
                row = conn.execute("SELECT * FROM financiamentos WHERE id=? AND usuario_id=?", (fid, uid)).fetchone()
                if row:
                    pv_r    = _centavos_to_reais(row["pv"], 0.0)
                    taxa    = float(row["taxa_mes"] or 0)
                    prazo   = int(row["prazo"] or 1)
                    sistema = (row["sistema"] or "PRICE").upper()
                    pagas   = int(row["parcelas_pagas"] or 0)

                    if pagas >= prazo:
                        flash("Financiamento já quitado! 🎉", "success")
                    else:
                        tabela = _tabela_price(pv_r, taxa, prazo) if sistema=="PRICE" else _tabela_sac(pv_r, taxa, prazo)
                        if pagas < len(tabela):
                            prest_cents = int(round(tabela[pagas]["prestacao"] * 100))
                        else:
                            prest_cents = 0
                        nova_pagas = pagas + 1
                        novo_status = "QUITADO" if nova_pagas >= prazo else _normalizar_status(row["status"] if "status" in row.keys() else "EM_ANDAMENTO")
                        conn.execute(
                            "UPDATE financiamentos SET parcelas_pagas=?, status=? WHERE id=? AND usuario_id=?",
                            (nova_pagas, novo_status, fid, uid),
                        )
                        meio = f"conta_{row['id_conta']}" if row["id_conta"] else "pix"
                        competencia_atual = date.today().isoformat()[:7]
                        tag_impl = f"implantacao-financiamento:{fid}:{competencia_atual}"
                        _, lanc_expr = _lancamentos_sql_ctx(conn, "financiamento:pagar")
                        pend = conn.execute(
                            f"SELECT id FROM lancamentos WHERE usuario_id = ? AND COALESCE({lanc_expr['tags']},'') LIKE ? AND substr({lanc_expr['ciclo_ref']},1,7) = ? AND COALESCE({lanc_expr['realizado']},'NAO') = 'NAO' ORDER BY id DESC LIMIT 1",
                            (uid, f'%{tag_impl}%', competencia_atual),
                        ).fetchone()
                        if pend:
                            conn.execute(
                                "UPDATE lancamentos SET valor=?, descricao=?, data_competencia=?, vencimento=?, data_pagamento=?, id_categoria=?, meio_pagamento=?, ano_mes_ciclo=?, realizado='SIM', tags=? WHERE id=? AND usuario_id=?",
                                (-abs(prest_cents), f"Prestação {nova_pagas}/{prazo} — {row['nome']}", date.today().isoformat(), date.today().isoformat(), date.today().isoformat(), row["id_categoria"], meio, competencia_atual, tag_impl, int(pend['id']), uid),
                            )
                        else:
                            _inserir_lancamento(
                                conn, uid, -abs(int(prest_cents)), f"Prestação {nova_pagas}/{prazo} — {row['nome']}", None,
                                row["id_categoria"], None, meio, date.today().isoformat(), date.today().isoformat(),
                                date.today().isoformat(), "SIM", 0, tags=tag_impl
                            )
                        saldo_cents = 0
                        if nova_pagas < len(tabela):
                            saldo_cents = int(round(tabela[nova_pagas]["saldo"] * 100))
                        bem_id, divida_id = _upsert_patrimonio_financiamento(
                            conn,
                            uid,
                            row['nome'],
                            int(row['valor_total'] or (row['pv'] or 0)),
                            saldo_cents,
                            row['id_patrimonio_bem'] if 'id_patrimonio_bem' in row.keys() else None,
                            row['id_patrimonio_divida'] if 'id_patrimonio_divida' in row.keys() else None,
                        )
                        conn.execute(
                            "UPDATE financiamentos SET id_patrimonio_bem=?, id_patrimonio_divida=? WHERE id=? AND usuario_id=?",
                            (bem_id, divida_id, fid, uid),
                        )
                        conn.commit()
                        flash(f"Pagamento {nova_pagas}/{prazo} registrado, lançado e refletido no patrimônio! ✅", "success")

            return redirect(url_for("financiamento.financiamentos"))

        rows = conn.execute(
            "SELECT f.*, c.nome AS cat_nome FROM financiamentos f LEFT JOIN categorias c ON c.id=f.id_categoria WHERE f.usuario_id=? AND COALESCE(f.ativo,1)=1 ORDER BY f.id DESC",
            (uid,),
        ).fetchall()
        categorias = _fetch_categorias_visiveis(conn, uid)
        contas = conn.execute("SELECT id, nome FROM contas WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall()

    return render_template(
        "financiamentos.html",
        financiamentos=[_enrich(r) for r in rows],
        categorias=categorias,
        contas=contas,
        hoje=date.today().isoformat(),
        version=APP_VERSION,
    )


@bp.route("/api/financiamento/tabela", methods=["POST"])
@login_required
def api_tabela():
    try:
        data         = request.get_json(force=True) or {}
        valor_total  = float(data.get("valor_total")  or 0)
        valor_entrada= float(data.get("valor_entrada") or 0)
        taxa_mes     = _parse_float(data.get("taxa_juros_mes") or 0)
        prazo        = int(data.get("prazo_meses") or 0)
        sistema      = str(data.get("sistema","PRICE")).upper()
        pv           = max(0.0, valor_total - valor_entrada)

        if pv <= 0 or prazo < 1:
            return jsonify({"ok":False,"mensagem":"Preencha valor e prazo."})

        tabela = _tabela_price(pv,taxa_mes,prazo) if sistema=="PRICE" else _tabela_sac(pv,taxa_mes,prazo)
        return jsonify({
            "ok":True,
            "tabela":tabela,
            "total_pago":round(sum(r["prestacao"] for r in tabela),2),
            "total_juros":round(sum(r["juros"] for r in tabela),2),
        })
    except Exception as exc:
        return jsonify({"ok":False,"mensagem":str(exc)}), 500


@bp.route("/api/financiamento/comparativo", methods=["POST"])
@login_required
def api_comparativo():
    """
    NOVO-SAC-PRICE-001 (v50): Retorna comparativo lado a lado SAC vs Price.
    Inclui tabela completa, totais, economia e gráfico de evolução de saldo devedor.
    """
    try:
        data          = request.get_json(force=True) or {}
        valor_total   = float(data.get("valor_total")  or 0)
        valor_entrada = float(data.get("valor_entrada") or 0)
        taxa_mes      = _parse_float(data.get("taxa_juros_mes") or 0)
        prazo         = int(data.get("prazo_meses") or 0)
        pv            = max(0.0, valor_total - valor_entrada)

        if pv <= 0 or prazo < 1:
            return jsonify({"ok": False, "mensagem": "Preencha valor financiado e prazo."})

        tab_price = _tabela_price(pv, taxa_mes, prazo)
        tab_sac   = _tabela_sac(pv, taxa_mes, prazo)

        price_total_pago   = round(sum(r["prestacao"] for r in tab_price), 2)
        price_total_juros  = round(sum(r["juros"]     for r in tab_price), 2)
        sac_total_pago     = round(sum(r["prestacao"] for r in tab_sac),   2)
        sac_total_juros    = round(sum(r["juros"]     for r in tab_sac),   2)

        economia_juros = round(price_total_juros - sac_total_juros, 2)
        economia_total = round(price_total_pago  - sac_total_pago,  2)

        # Evolução do saldo devedor para gráfico (a cada 6 meses)
        grafico_saldos = []
        step = max(1, prazo // 24)  # máximo 24 pontos
        for i in range(0, len(tab_price), step):
            grafico_saldos.append({
                "parcela":     tab_price[i]["parcela"],
                "saldo_price": round(tab_price[i]["saldo"], 2),
                "saldo_sac":   round(tab_sac[i]["saldo"]   if i < len(tab_sac) else 0, 2),
                "juros_price": round(tab_price[i]["juros"], 2),
                "juros_sac":   round(tab_sac[i]["juros"]   if i < len(tab_sac) else 0, 2),
            })

        # Comparativo parcela por parcela (limitado a 360)
        comparativo = []
        for i in range(min(len(tab_price), len(tab_sac), 360)):
            comparativo.append({
                "parcela":          tab_price[i]["parcela"],
                "price_prestacao":  round(tab_price[i]["prestacao"],  2),
                "price_juros":      round(tab_price[i]["juros"],      2),
                "price_amort":      round(tab_price[i]["amortizacao"],2),
                "price_saldo":      round(tab_price[i]["saldo"],      2),
                "sac_prestacao":    round(tab_sac[i]["prestacao"],    2),
                "sac_juros":        round(tab_sac[i]["juros"],        2),
                "sac_amort":        round(tab_sac[i]["amortizacao"],  2),
                "sac_saldo":        round(tab_sac[i]["saldo"],        2),
            })

        return jsonify({
            "ok": True,
            "pv": round(pv, 2),
            "prazo": prazo,
            "taxa_mes": taxa_mes,
            "price": {
                "prestacao_inicial": round(tab_price[0]["prestacao"], 2) if tab_price else 0,
                "prestacao_final":   round(tab_price[-1]["prestacao"],2) if tab_price else 0,
                "total_pago":        price_total_pago,
                "total_juros":       price_total_juros,
            },
            "sac": {
                "prestacao_inicial": round(tab_sac[0]["prestacao"], 2) if tab_sac else 0,
                "prestacao_final":   round(tab_sac[-1]["prestacao"],2) if tab_sac else 0,
                "total_pago":        sac_total_pago,
                "total_juros":       sac_total_juros,
            },
            "economia_juros": economia_juros,
            "economia_total":  economia_total,
            "grafico_saldos":  grafico_saldos,
            "comparativo":     comparativo,
        })
    except Exception as exc:
        return jsonify({"ok": False, "mensagem": str(exc)}), 500
