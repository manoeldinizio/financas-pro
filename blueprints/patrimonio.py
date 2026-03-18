from __future__ import annotations

import logging
_log = logging.getLogger(__name__)

from datetime import datetime, date, timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection, registrar_fallback_schema
from settings import APP_VERSION
from common import _visao_where, gerar_recorrentes_do_mes, _validar_categoria_subcategoria
from services import _parse_centavos, _centavos_to_reais, _normalizar_valor_por_categoria

bp = Blueprint("patrimonio", __name__)


def _table_cols_patrimonio(conn, table: str) -> set[str]:
    try:
        return {str(r['name']) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except Exception:
        return set()


def _build_snapshot_upsert_sql(cols: list[str]) -> str:
    placeholders = ", ".join(["?"] * len(cols))
    updates = ", ".join([f"{col}=excluded.{col}" for col in cols if col not in {"usuario_id", "ano_mes"}])
    return (
        f"INSERT INTO patrimonio_snapshots ({', '.join(cols)}) VALUES ({placeholders}) "
        f"ON CONFLICT(usuario_id, ano_mes) DO UPDATE SET {updates}"
    )


def _normalizar_snapshots_patrimonio(rows, cols: set[str]) -> list[dict]:
    legacy_cols = {'total_bens', 'total_investimentos', 'total_reserva', 'total_dividas', 'saldo_contas'}
    if legacy_cols.intersection(cols):
        registrar_fallback_schema(
            'patrimonio:snapshots:legacy-load',
            'Fallback de schema antigo em patrimonio_snapshots: leitura compatível com colunas antigas e novas.',
        )
    snaps = []
    for row in rows:
        d = dict(row)
        total_fixa = int(d.get('total_fixa') or 0)
        total_variavel = int(d.get('total_variavel') or 0)
        patrimonio_liquido = int(d.get('patrimonio_liquido') or 0)
        if not patrimonio_liquido and legacy_cols.intersection(cols):
            patrimonio_liquido = (
                int(d.get('saldo_contas') or 0)
                + int(d.get('total_bens') or 0)
                + int(d.get('total_investimentos') or 0)
                + int(d.get('total_reserva') or 0)
                - int(d.get('total_dividas') or 0)
            )
        pct_variavel = d.get('pct_variavel')
        if pct_variavel in (None, ''):
            base = total_fixa + total_variavel
            pct_variavel = round((total_variavel / base) * 100.0, 1) if base > 0 else 0.0
        else:
            try:
                pct_variavel = round(float(pct_variavel), 1)
            except Exception:
                pct_variavel = 0.0
        d['patrimonio_liquido'] = _centavos_to_reais(patrimonio_liquido, 0.0)
        d['total_fixa'] = _centavos_to_reais(total_fixa, 0.0)
        d['total_variavel'] = _centavos_to_reais(total_variavel, 0.0)
        d['pct_variavel'] = pct_variavel
        snaps.append(d)
    return snaps

@bp.route("/patrimonio", methods=["GET", "POST"])
@login_required
def patrimonio_ultimate():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        if request.method == "POST":
            acao = request.form.get("acao")
            if acao == "add":
                conn.execute(
                    "INSERT INTO patrimonio (tipo, descricao, instituicao, valor, acumulado, classe_investimento, saldo_devedor, prazo_projeto, ano_alvo, data_atualizacao, usuario_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        (request.form.get("tipo") or "bem").strip().lower(), request.form.get("descricao"), request.form.get("instituicao"),
                        _parse_centavos(request.form.get("valor")), _parse_centavos(request.form.get("acumulado")), request.form.get("classe_investimento"),
                        _parse_centavos(request.form.get("saldo_devedor")), request.form.get("prazo_projeto"), request.form.get("ano_alvo"),
                        date.today().strftime("%Y-%m-%d"), uid
                    )
                )
                conn.commit()
                flash("Item adicionado ao patrimônio.", "success")
            elif acao == "snapshot":
                ano_mes = (request.form.get("ano_mes") or datetime.now().strftime("%Y-%m")).strip()
                patr_rows = conn.execute("SELECT * FROM patrimonio WHERE usuario_id = ?", (uid,)).fetchall()
                total_bens = total_investimentos = total_dividas = total_reserva = total_fixa = total_variavel = 0
                for p in patr_rows:
                    val = p["valor"] or 0
                    acum = p["acumulado"] or 0
                    sd = p["saldo_devedor"] or 0
                    t = str(p["tipo"]).lower()
                    cl = str(p["classe_investimento"] or "").lower()
                    if t == "bem": total_bens += val
                    elif t == "investimento":
                        total_investimentos += val
                        if cl == "fixa": total_fixa += val
                        elif cl in ("variável", "variavel"): total_variavel += val
                    elif t == "divida": total_dividas += sd
                    elif t == "projeto": total_reserva += acum
                contas = conn.execute("SELECT saldo_atual FROM contas WHERE usuario_id = ?", (uid,)).fetchall()
                saldo_contas = sum(int(c["saldo_atual"] or 0) for c in contas)
                pl = saldo_contas + total_bens + total_investimentos + total_reserva - total_dividas
                snap_cols = _table_cols_patrimonio(conn, 'patrimonio_snapshots')
                if {'total_ativos', 'total_passivos', 'pct_variavel'} - snap_cols:
                    registrar_fallback_schema(
                        'patrimonio:snapshots:legacy-save',
                        'Fallback de schema antigo em patrimonio_snapshots: salvando snapshot com compatibilidade entre colunas antigas e novas.',
                    )
                pct_variavel = round((total_variavel / (total_fixa + total_variavel) * 100.0), 1) if (total_fixa + total_variavel) > 0 else 0.0
                payload = {
                    'usuario_id': uid,
                    'ano_mes': ano_mes,
                    'patrimonio_liquido': pl,
                    'total_fixa': total_fixa,
                    'total_variavel': total_variavel,
                }
                if 'total_ativos' in snap_cols:
                    payload['total_ativos'] = saldo_contas + total_bens + total_investimentos + total_reserva
                if 'total_passivos' in snap_cols:
                    payload['total_passivos'] = total_dividas
                if 'pct_variavel' in snap_cols:
                    payload['pct_variavel'] = pct_variavel
                legacy_payload = {
                    'total_bens': total_bens,
                    'total_investimentos': total_investimentos,
                    'total_reserva': total_reserva,
                    'total_dividas': total_dividas,
                    'saldo_contas': saldo_contas,
                }
                for col, value in legacy_payload.items():
                    if col in snap_cols:
                        payload[col] = value
                ordered_cols = list(payload.keys())
                conn.execute(_build_snapshot_upsert_sql(ordered_cols), tuple(payload[col] for col in ordered_cols))
                conn.commit()
                flash(f"Snapshot de {ano_mes} salvo com sucesso!", "success")
            return redirect(url_for("patrimonio.patrimonio_ultimate"))
        
        # GET: Listagem e Preparação dos Dados
        rows = conn.execute("SELECT * FROM patrimonio WHERE usuario_id = ? ORDER BY id DESC", (uid,)).fetchall()
        itens = []
        bens, investimentos, dividas, projetos = [], [], [], []
        total_bens = total_investimentos = total_dividas = total_reserva = total_fixa = total_variavel = 0
        
        for r in rows:
            d = dict(r)
            val = d["valor"] or 0
            acum = d["acumulado"] or 0
            sd = d["saldo_devedor"] or 0
            t = str(d["tipo"]).lower()
            cl = str(d["classe_investimento"] or "").lower()
            
            if t == "bem": total_bens += val
            elif t == "investimento":
                total_investimentos += val
                if cl == "fixa": total_fixa += val
                elif cl in ("variável", "variavel"): total_variavel += val
            elif t == "divida": total_dividas += sd
            elif t == "projeto": total_reserva += acum

            d["valor"] = _centavos_to_reais(val, 0.0)
            d["acumulado"] = _centavos_to_reais(acum, 0.0)
            d["saldo_devedor"] = _centavos_to_reais(sd, 0.0)
            itens.append(d)
            
            if t == "bem": bens.append(d)
            elif t == "investimento": investimentos.append(d)
            elif t == "divida": dividas.append(d)
            elif t == "projeto": projetos.append(d)
        
        contas = conn.execute("SELECT saldo_atual FROM contas WHERE usuario_id = ?", (uid,)).fetchall()
        saldo_contas = sum(int(c["saldo_atual"] or 0) for c in contas)
        
        total_ativos_cents = saldo_contas + total_bens + total_investimentos + total_reserva
        resumo = {
            "ativos": _centavos_to_reais(total_ativos_cents, 0.0),
            "passivos": _centavos_to_reais(total_dividas, 0.0),
            "liquido": _centavos_to_reais(total_ativos_cents - total_dividas, 0.0),
            "fixa": _centavos_to_reais(total_fixa, 0.0),
            "variavel": _centavos_to_reais(total_variavel, 0.0),
            "pct_variavel": (total_variavel / (total_fixa + total_variavel) * 100.0) if (total_fixa + total_variavel) > 0 else 0.0
        }
        
        snap_cols = _table_cols_patrimonio(conn, 'patrimonio_snapshots')
        snaps_rows = conn.execute("SELECT * FROM patrimonio_snapshots WHERE usuario_id = ? ORDER BY ano_mes DESC LIMIT 12", (uid,)).fetchall()
        snaps = _normalizar_snapshots_patrimonio(snaps_rows, snap_cols)

        return render_template(
            "patrimonio.html", 
            itens=itens, bens=bens, investimentos=investimentos, dividas=dividas, 
            projetos=projetos, resumo=resumo, snapshots=snaps, 
            app_version=APP_VERSION
        )

@bp.route("/editar_patrimonio/<int:id>", methods=["POST"])
@login_required
def editar_patrimonio(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        conn.execute(
            "UPDATE patrimonio SET descricao=?, instituicao=?, valor=?, acumulado=?, classe_investimento=?, saldo_devedor=?, prazo_projeto=?, ano_alvo=?, data_atualizacao=? WHERE id=? AND usuario_id=?",
            (
                request.form.get("descricao"), request.form.get("instituicao"),
                _parse_centavos(request.form.get("valor")), _parse_centavos(request.form.get("acumulado")),
                request.form.get("classe_investimento"), _parse_centavos(request.form.get("saldo_devedor")),
                request.form.get("prazo_projeto"), request.form.get("ano_alvo"),
                date.today().strftime("%Y-%m-%d"), id, uid
            )
        )
        conn.commit()
    flash("Item atualizado.", "success")
    return redirect(url_for("patrimonio.patrimonio_ultimate"))

@bp.route("/deletar_patrimonio/<int:id>", methods=["POST"])
@login_required
def deletar_patrimonio(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        conn.execute("DELETE FROM patrimonio WHERE id = ? AND usuario_id = ?", (id, uid))
        conn.commit()
    flash("Item removido.", "success")
    return redirect(url_for("patrimonio.patrimonio_ultimate"))

@bp.route("/recorrentes", methods=["GET", "POST"])
@login_required
def recorrentes():
    uid = int(current_user.id)

    def _proxima_execucao(rec: dict) -> tuple[str, str]:
        hoje = date.today()
        freq = (rec.get("frequencia") or "mensal").lower().strip()
        dia_venc = int(rec.get("dia_vencimento") or 1)
        try:
            if freq == "semanal":
                ds = int(rec.get("dia_semana") or 0)
                delta = (ds - hoje.weekday()) % 7
                prox = hoje if delta == 0 else hoje + timedelta(days=delta)
            elif freq == "anual":
                mv = int(rec.get("mes_vencimento") or hoje.month)
                ano = hoje.year
                max_day = __import__('calendar').monthrange(ano, mv)[1]
                prox = date(ano, mv, min(dia_venc, max_day))
                if prox < hoje:
                    ano += 1
                    max_day = __import__('calendar').monthrange(ano, mv)[1]
                    prox = date(ano, mv, min(dia_venc, max_day))
            else:
                ano = hoje.year
                mes = hoje.month
                max_day = __import__('calendar').monthrange(ano, mes)[1]
                prox = date(ano, mes, min(dia_venc, max_day))
                if prox < hoje:
                    if mes == 12:
                        ano += 1
                        mes = 1
                    else:
                        mes += 1
                    max_day = __import__('calendar').monthrange(ano, mes)[1]
                    prox = date(ano, mes, min(dia_venc, max_day))
            return prox.isoformat(), prox.strftime("%d/%m/%Y")
        except Exception:
            return "", "—"

    with get_db_connection() as conn:
        if request.method == "POST":
            acao = request.form.get("acao")
            if acao == "add":
                id_cat_raw = request.form.get("id_categoria")
                id_sub_raw = request.form.get("id_subcategoria")
                id_categoria, id_subcategoria = _validar_categoria_subcategoria(conn, uid, id_cat_raw, id_sub_raw)
                valor_centavos = _normalizar_valor_por_categoria(conn, id_categoria, _parse_centavos(request.form.get("valor")))
                debito_auto = 1 if request.form.get("debito_automatico") == "1" else 0
                frequencia = (request.form.get("frequencia") or "mensal").lower().strip()
                dia_semana_raw = request.form.get("dia_semana")
                mes_vencimento_raw = request.form.get("mes_vencimento")
                dia_semana = int(dia_semana_raw) if dia_semana_raw and dia_semana_raw.isdigit() else None
                mes_vencimento = int(mes_vencimento_raw) if mes_vencimento_raw and mes_vencimento_raw.isdigit() else None
                conn.execute(
                    "INSERT INTO recorrentes (usuario_id, descricao, valor, id_categoria, id_subcategoria, meio_pagamento, dia_vencimento, debito_automatico, frequencia, dia_semana, mes_vencimento, ativo) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)",
                    (uid, request.form.get("descricao"), valor_centavos, id_categoria, id_subcategoria, request.form.get("meio_pagamento"), int(request.form.get("dia_vencimento") or 1), debito_auto, frequencia, dia_semana, mes_vencimento),
                )
                mes_atual = datetime.now().strftime("%Y-%m")
                gerar_recorrentes_do_mes(conn, uid, mes_atual)
                conn.commit()
                flash("Assinatura/recorrência adicionada.", "success")
            return redirect(url_for("patrimonio.recorrentes"))

        rows = conn.execute(
            "SELECT r.*, c.nome AS cat_nome, c.tipo AS cat_tipo, s.nome AS sub_nome "
            "FROM recorrentes r "
            "LEFT JOIN categorias c ON r.id_categoria = c.id "
            "LEFT JOIN subcategorias s ON r.id_subcategoria = s.id "
            "WHERE r.usuario_id = ? ORDER BY r.dia_vencimento ASC, r.descricao ASC",
            (uid,),
        ).fetchall()
        recs = []
        total_entradas = 0.0
        total_saidas = 0.0
        debito_auto_count = 0
        for r in rows:
            d = dict(r)
            d["valor"] = _centavos_to_reais(d.get("valor"), 0.0)
            mp = d.get("meio_pagamento") or ""
            if mp.startswith("conta_"):
                row_meio = conn.execute("SELECT nome FROM contas WHERE id=? AND usuario_id=?", (int(mp.split('_')[1]), uid)).fetchone()
                d["meio_tipo"] = "Conta"
                d["meio_nome"] = row_meio["nome"] if row_meio else "Conta"
            elif mp.startswith("pix_"):
                row_meio = conn.execute("SELECT nome FROM contas WHERE id=? AND usuario_id=?", (int(mp.split('_')[1]), uid)).fetchone()
                d["meio_tipo"] = "Pix"
                d["meio_nome"] = row_meio["nome"] if row_meio else "Pix"
            elif mp.startswith("cartao_"):
                row_meio = conn.execute("SELECT nome FROM cartoes WHERE id=? AND usuario_id=?", (int(mp.split('_')[1]), uid)).fetchone()
                d["meio_tipo"] = "Cartão"
                d["meio_nome"] = row_meio["nome"] if row_meio else "Cartão"
            else:
                d["meio_tipo"] = "Dinheiro"
                d["meio_nome"] = "Dinheiro"

            natureza = "Entrada" if (d.get("cat_tipo") == "Receita" or float(d.get("valor") or 0) > 0) else "Saída"
            d["natureza"] = natureza
            if natureza == "Entrada":
                total_entradas += abs(float(d.get("valor") or 0))
            else:
                total_saidas += abs(float(d.get("valor") or 0))
            if int(d.get("debito_automatico") or 0):
                debito_auto_count += 1
            prox_iso, prox_label = _proxima_execucao(d)
            d["proxima_execucao_iso"] = prox_iso
            d["proxima_execucao"] = prox_label
            freq = (d.get("frequencia") or "mensal").lower().strip()
            d["frequencia_label"] = {"mensal": "Mensal", "semanal": "Semanal", "anual": "Anual"}.get(freq, "Mensal")
            recs.append(d)

        recs.sort(key=lambda item: (item.get("proxima_execucao_iso") or "9999-12-31", item.get("descricao") or ""))
        categorias = conn.execute("SELECT id, nome, tipo FROM categorias WHERE (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 ORDER BY tipo, nome", (uid,)).fetchall()
        contas = conn.execute("SELECT id, nome FROM contas WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()
        cartoes = conn.execute("SELECT id, nome FROM cartoes WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()

        resumo = {
            "ativos": len(recs),
            "entradas": round(total_entradas, 2),
            "saidas": round(total_saidas, 2),
            "debito_automatico": debito_auto_count,
        }
        return render_template(
            "recorrentes.html",
            recorrentes=recs,
            categorias=[dict(c) for c in categorias],
            contas=[dict(c) for c in contas],
            cartoes=[dict(c) for c in cartoes],
            resumo=resumo,
            app_version=APP_VERSION,
        )

@bp.route("/deletar_recorrente/<int:id>", methods=["POST"])
@login_required
def deletar_recorrente(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        execucoes = conn.execute(
            "SELECT lancamento_id FROM recorrentes_execucoes WHERE recorrente_id = ? AND usuario_id = ?",
            (id, uid)
        ).fetchall()
        for ex in execucoes:
            lanc_id = ex["lancamento_id"]
            lanc = conn.execute(
                "SELECT realizado FROM lancamentos WHERE id = ? AND usuario_id = ?",
                (lanc_id, uid)
            ).fetchone()
            if lanc and str(lanc["realizado"] or "SIM").upper() == "NAO":
                conn.execute("DELETE FROM lancamentos WHERE id = ? AND usuario_id = ?", (lanc_id, uid))
        conn.execute("DELETE FROM recorrentes WHERE id = ? AND usuario_id = ?", (id, uid))
        conn.execute("DELETE FROM recorrentes_execucoes WHERE recorrente_id = ? AND usuario_id = ?", (id, uid))
        conn.commit()
        flash("Assinatura removida.", "success")
    return redirect(url_for("patrimonio.recorrentes"))