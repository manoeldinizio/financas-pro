from __future__ import annotations


import calendar
import logging
_log = logging.getLogger(__name__)
import sqlite3
import uuid
from datetime import datetime, date, timedelta
from io import BytesIO
from typing import Optional

import pandas as pd

log = logging.getLogger(__name__)
from flask import Blueprint, flash, redirect, render_template, request, send_file, session, url_for
from flask_login import current_user, login_required

from database import get_db_connection
from settings import APP_VERSION
from common import _visao_where, _card_cycle_info, _balance_conta_ate, sanitize_excel_dataframe, _lancamentos_sql_ctx
from financial_queries import resumo_fluxo_mes
from implantacao_snapshots import cartoes_snapshot_map, competencia_snapshot_cartao, fatura_aberta_snapshot_cartao, snapshot_cols
from services import _ajustar_saldo_conta, _conta_id_from_meio, _cartao_id_from_meio, _parse_centavos, _centavos_to_reais, _safe_ymd

bp = Blueprint("contas", __name__)


def _safe_int(value, default: int = 0, *, min_value: int | None = None, max_value: int | None = None) -> int:
    try:
        result = int(str(value).strip())
    except (TypeError, ValueError):
        result = int(default)
    if min_value is not None:
        result = max(min_value, result)
    if max_value is not None:
        result = min(max_value, result)
    return result


def _resolve_mes_referencia(raw_value: str | None = None) -> str:
    mes_raw = (raw_value or "").strip()
    import re as _re
    if not _re.fullmatch(r"\d{4}-\d{2}", mes_raw):
        mes_raw = datetime.now().strftime("%Y-%m")
    return mes_raw


def _build_contas_cartoes_context(conn: sqlite3.Connection, uid: int, mes: str) -> dict:
    y, m = [int(x) for x in mes.split("-")]
    dt_ini_prev = (datetime.strptime(f"{mes}-01", "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    dt_fim = f"{mes}-{calendar.monthrange(y, m)[1]:02d}"

    _, lanc_expr = _lancamentos_sql_ctx(conn, "contas:conta_cartao")
    _, _, modo_casa_eff, casa_id = _visao_where(conn, uid)
    casa_id_view = casa_id if modo_casa_eff else None

    contas = [dict(c) for c in conn.execute("SELECT * FROM contas WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()]
    for c in contas:
        c["saldo_inicial"] = _centavos_to_reais(c.get("saldo_inicial"), 0.0)
        c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)

    cartoes = [dict(c) for c in conn.execute(
        "SELECT c.*, ct.nome as conta_nome FROM cartoes c LEFT JOIN contas ct ON ct.id = c.id_conta AND ct.usuario_id = c.usuario_id WHERE c.usuario_id = ? ORDER BY c.nome",
        (uid,),
    ).fetchall()]
    for ca in cartoes:
        ca["limite"] = _centavos_to_reais(ca.get("limite"), 0.0)

    contas_view = []
    for c in contas:
        cid = int(c["id"])
        row_mov = resumo_fluxo_mes(
            conn,
            uid,
            mes,
            contexto='contas:conta_cartao:movimento',
            extra_where_sql='AND l.meio_pagamento = ?',
            extra_params=(f'conta_{cid}',),
            somente_realizados=True,
        )

        trf_row = conn.execute(
            "SELECT "
            "COALESCE(SUM(CASE WHEN conta_destino=? THEN valor ELSE 0 END),0) AS trf_entrada, "
            "COALESCE(SUM(CASE WHEN conta_origem=? THEN valor ELSE 0 END),0) AS trf_saida "
            "FROM transferencias WHERE usuario_id=? AND strftime('%Y-%m', data_competencia)=?",
            (cid, cid, uid, mes)
        ).fetchone()
        pag_row = conn.execute(
            "SELECT COALESCE(SUM(valor),0) AS total FROM pagamentos_fatura "
            "WHERE usuario_id=? AND conta_id=? AND strftime('%Y-%m', data_pagamento)=?",
            (uid, cid, mes)
        ).fetchone()
        entradas = _centavos_to_reais(row_mov["entradas_cent"], 0.0) + _centavos_to_reais(trf_row["trf_entrada"], 0.0)
        saidas = _centavos_to_reais(row_mov["saidas_cent"], 0.0) + _centavos_to_reais(trf_row["trf_saida"], 0.0) + _centavos_to_reais(pag_row["total"], 0.0)

        contas_view.append({
            "id": cid,
            "nome": c["nome"],
            "saldo_ini": _centavos_to_reais(_balance_conta_ate(conn, uid, cid, dt_ini_prev, casa_id_view), 0.0),
            "entradas": entradas,
            "saidas": saidas,
            "saldo_fim": _centavos_to_reais(_balance_conta_ate(conn, uid, cid, dt_fim, casa_id_view), 0.0),
            "saldo_atual": float(c["saldo_atual"] or 0.0),
            "compartilhada": int(c.get("compartilhada") or 0),
        })

    cartoes_implantados = cartoes_snapshot_map(conn, uid, contexto='contas:cartoes_snapshot')
    cartoes_view = []
    for ca in cartoes:
        meio = f"cartao_{ca['id']}"
        ciclo_expr = lanc_expr["ciclo_ref"]

        raw_total_ciclo_cent = int(conn.execute(
            f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ? AND {ciclo_expr} = ?",
            (uid, meio, mes),
        ).fetchone()["total"] or 0)
        raw_pendente_ciclo_cent = int(conn.execute(
            f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ? AND {ciclo_expr} = ? AND COALESCE({lanc_expr['realizado']},'SIM') = 'NAO'",
            (uid, meio, mes),
        ).fetchone()["total"] or 0)
        raw_pendente_global_cent = int(conn.execute(
            f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ? AND COALESCE({lanc_expr['realizado']},'SIM') = 'NAO'",
            (uid, meio),
        ).fetchone()["total"] or 0)
        total_lancamentos = int(conn.execute(
            f"SELECT COUNT(*) AS total FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ? AND {ciclo_expr} = ?",
            (uid, meio, mes),
        ).fetchone()["total"] or 0)

        snapshot = cartoes_implantados.get(int(ca["id"]))
        limite_utilizado_implantado_cent = 0
        fatura_implantada_cent = 0
        if snapshot:
            try:
                limite_utilizado_implantado_cent = max(
                    int(snapshot.get("limite_utilizado") or 0),
                    int(snapshot.get("fatura_aberta") or 0),
                )
            except (TypeError, ValueError):
                limite_utilizado_implantado_cent = 0
            fatura_implantada_cent = fatura_aberta_snapshot_cartao(snapshot, mes, dia_fechamento=int(ca.get('dia_fechamento') or 1), dia_vencimento=int(ca.get('dia_vencimento') or 10), contexto='contas:conta_cartao:fatura_implantada')

        total_ciclo_cent = max(0, -raw_total_ciclo_cent) + fatura_implantada_cent
        pendente_ciclo_cent = max(0, -raw_pendente_ciclo_cent) + fatura_implantada_cent
        pendente_global_cent = max(0, -raw_pendente_global_cent) + limite_utilizado_implantado_cent

        limite_reais = float(ca["limite"] or 0.0)
        pendente_global_reais = _centavos_to_reais(pendente_global_cent, 0.0)
        disponivel_reais = max(0.0, limite_reais - pendente_global_reais)
        pct_uso = ((pendente_global_reais / limite_reais) * 100.0) if limite_reais > 0 else 0.0

        pf = conn.execute(
            "SELECT valor, data_pagamento FROM pagamentos_fatura WHERE usuario_id = ? AND cartao_id = ? AND ano_mes = ? ORDER BY id DESC LIMIT 1",
            (uid, ca["id"], mes),
        ).fetchone()

        cartoes_view.append({
            "id": ca["id"],
            "nome": ca["nome"],
            "conta_nome": ca.get("conta_nome") or "Sem conta vinculada",
            "limite": limite_reais,
            "total_ciclo": _centavos_to_reais(total_ciclo_cent, 0.0),
            "pendente": _centavos_to_reais(pendente_ciclo_cent, 0.0),
            "pago": max(0.0, _centavos_to_reais(total_ciclo_cent - pendente_ciclo_cent, 0.0)),
            "disponivel": disponivel_reais,
            "fechamento": int(ca.get("dia_fechamento") or 1),
            "vencimento": int(ca.get("dia_vencimento") or 10),
            "fatura_paga": bool(pf and pendente_ciclo_cent == 0 and total_ciclo_cent > 0),
            "fatura_pago_valor": _centavos_to_reais(pf["valor"], 0.0) if pf else 0.0,
            "fatura_pago_data": pf["data_pagamento"] if pf else None,
            "pct_uso": pct_uso,
            "total_lancamentos": total_lancamentos,
            "implantado_limite_utilizado": _centavos_to_reais(limite_utilizado_implantado_cent, 0.0),
            "implantada_fatura_aberta": _centavos_to_reais(fatura_implantada_cent, 0.0),
            "usa_snapshot_implantacao": bool(snapshot and (limite_utilizado_implantado_cent > 0 or fatura_implantada_cent > 0)),
            "mes_fatura_implantada": competencia_snapshot_cartao(snapshot, dia_fechamento=int(ca.get('dia_fechamento') or 1), dia_vencimento=int(ca.get('dia_vencimento') or 10), contexto='contas:conta_cartao:mes_implantado'),
        })

    resumo = {
        "saldo_total": round(sum(float(c.get("saldo_atual") or 0.0) for c in contas_view), 2),
        "qtd_contas": len(contas_view),
        "entradas": round(sum(float(c.get("entradas") or 0.0) for c in contas_view), 2),
        "saidas": round(sum(float(c.get("saidas") or 0.0) for c in contas_view), 2),
        "saldo_mes": round(sum(float(c.get("entradas") or 0.0) - float(c.get("saidas") or 0.0) for c in contas_view), 2),
        "limite_total": round(sum(float(c.get("limite") or 0.0) for c in cartoes_view), 2),
        "disponivel_cartoes": round(sum(float(c.get("disponivel") or 0.0) for c in cartoes_view), 2),
        "pendente_cartoes": round(sum(float(c.get("pendente") or 0.0) for c in cartoes_view), 2),
        "fatura_ciclo": round(sum(float(c.get("total_ciclo") or 0.0) for c in cartoes_view), 2),
        "alertas_cartoes": sum(1 for c in cartoes_view if float(c.get("pendente") or 0.0) > 0 or float(c.get("pct_uso") or 0.0) >= 85.0 or c.get("conta_nome") == "Sem conta vinculada"),
    }

    return {
        "mes": mes,
        "contas": contas_view,
        "cartoes": cartoes_view,
        "resumo": resumo,
        "app_version": APP_VERSION,
        "hoje_dia": date.today().day,
    }


@bp.route("/conta-cartao", methods=["GET"])
@login_required
def conta_cartao():
    uid = int(current_user.id)
    mes = _resolve_mes_referencia(request.args.get("mes"))
    with get_db_connection() as conn:
        return render_template("conta_cartao.html", **_build_contas_cartoes_context(conn, uid, mes))


@bp.route("/simular-cartao", methods=["GET"])
@login_required
def simular_cartao():
    uid = int(current_user.id)
    mes = _resolve_mes_referencia(request.args.get("mes"))
    with get_db_connection() as conn:
        ctx = _build_contas_cartoes_context(conn, uid, mes)
        return render_template("simular_cartao.html", **ctx)


@bp.route("/faturas", methods=["GET", "POST"])
@login_required
def faturas():
    uid = int(current_user.id)
    mes_raw = (request.args.get("mes") or datetime.now().strftime("%Y-%m")).strip()
    import re as _re
    mes = mes_raw if _re.fullmatch(r"\d{4}-\d{2}", mes_raw) else datetime.now().strftime("%Y-%m")
    with get_db_connection() as conn:
        _, lanc_expr = _lancamentos_sql_ctx(conn, "contas:faturas")
        if request.method == "POST":
            cartao_id = _safe_int(request.form.get("id_cartao"), 0)
            conta_id = _safe_int(request.form.get("id_conta"), 0)
            mes_fatura_raw = (request.form.get("mes_fatura") or mes).strip()
            mes_fatura = mes_fatura_raw if _re.fullmatch(r"\d{4}-\d{2}", mes_fatura_raw) else mes
            if not cartao_id or not conta_id:
                flash("Selecione um cartão e uma conta válidos para pagar a fatura.", "warning")
                return redirect(url_for("contas.faturas", mes=mes))
            data_pag = _safe_ymd(request.form.get("data_pagamento")) or date.today().isoformat()
            meio = f"cartao_{cartao_id}"

            if not conn.execute("SELECT id FROM cartoes WHERE id = ? AND usuario_id = ?", (cartao_id, uid)).fetchone():
                flash("Cartão inválido.", "warning")
                return redirect(url_for("contas.faturas", mes=mes))
            conta_row = conn.execute("SELECT id, nome FROM contas WHERE id = ? AND usuario_id = ?", (conta_id, uid)).fetchone()
            if not conta_row:
                flash("Conta inválida.", "warning")
                return redirect(url_for("contas.faturas", mes=mes))

            cartao_row = conn.execute("SELECT dia_fechamento, dia_vencimento FROM cartoes WHERE id = ? AND usuario_id = ?", (cartao_id, uid)).fetchone()
            dia_fechamento = int((cartao_row['dia_fechamento'] if cartao_row else 1) or 1)
            dia_vencimento = int((cartao_row['dia_vencimento'] if cartao_row else 10) or 10)
            snapshot = cartoes_snapshot_map(conn, uid, contexto='contas:faturas:snapshot').get(cartao_id)
            fatura_implantada_cent = fatura_aberta_snapshot_cartao(snapshot, mes_fatura, dia_fechamento=dia_fechamento, dia_vencimento=dia_vencimento, contexto='contas:faturas:fatura_implantada')
            ciclo_expr = lanc_expr["ciclo_ref"]
            total_real = int(
                conn.execute(
                    f"SELECT COALESCE(SUM(valor), 0) AS total "
                    f"FROM lancamentos "
                    f"WHERE usuario_id = ? "
                    f"  AND meio_pagamento = ? "
                    f"  AND {ciclo_expr} = ? "
                    f"  AND COALESCE({lanc_expr['realizado']},'SIM') = 'NAO'",
                    (uid, meio, mes_fatura),
                ).fetchone()["total"] or 0
            )
            oper_due_cent = max(0, -total_real)
            total_due_cent = oper_due_cent + fatura_implantada_cent

            ja_pago = conn.execute(
                "SELECT 1 FROM pagamentos_fatura WHERE cartao_id = ? AND ano_mes = ? AND usuario_id = ?",
                (cartao_id, mes_fatura, uid),
            ).fetchone()

            if ja_pago and total_due_cent > 0:
                flash("Já existe um pagamento registrado para esta fatura. Revise o ciclo antes de pagar novamente.", "warning")
            elif total_due_cent == 0:
                flash("Nenhuma pendência encontrada para este ciclo.", "info")
            elif total_real > 0 and fatura_implantada_cent == 0:
                flash("Esta fatura está com crédito líquido no ciclo. Não há valor a pagar agora.", "info")
            else:
                try:
                    _ajustar_saldo_conta(conn, conta_id, -total_due_cent, uid)
                    if oper_due_cent > 0:
                        conn.execute(
                            f"UPDATE lancamentos "
                            f"SET realizado = 'SIM', data_pagamento = ? "
                            f"WHERE usuario_id = ? "
                            f"  AND meio_pagamento = ? "
                            f"  AND {ciclo_expr} = ? "
                            f"  AND COALESCE({lanc_expr['realizado']},'SIM') = 'NAO'",
                            (data_pag, uid, meio, mes_fatura),
                        )
                    conn.execute(
                        "INSERT INTO pagamentos_fatura (cartao_id, ano_mes, conta_id, valor, data_pagamento, tag, usuario_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (cartao_id, mes_fatura, conta_id, total_due_cent, data_pag, f"FAT-{uuid.uuid4().hex[:10]}", uid),
                    )
                    if snapshot and fatura_implantada_cent > 0:
                        limite_implantado_atual = max(
                            int(snapshot.get("limite_utilizado") or 0),
                            int(snapshot.get("fatura_aberta") or 0),
                        )
                        limite_implantado_novo = max(0, limite_implantado_atual - fatura_implantada_cent)
                        snap_cols = snapshot_cols(conn, 'implantacao_cartoes_snapshot', contexto='contas:faturas:pay_snapshot')
                        set_parts = []
                        params_upd = []
                        if 'fatura_aberta' in snap_cols:
                            set_parts.append("fatura_aberta = 0")
                        if 'limite_utilizado' in snap_cols:
                            set_parts.append("limite_utilizado = ?")
                            params_upd.append(limite_implantado_novo)
                        if 'conta_id' in snap_cols:
                            set_parts.append("conta_id = ?")
                            params_upd.append(conta_id)
                        if 'conta_nome' in snap_cols:
                            set_parts.append("conta_nome = ?")
                            params_upd.append(conta_row["nome"])
                        if 'created_at' in snap_cols:
                            set_parts.append("created_at = datetime('now')")
                        if set_parts:
                            params_upd.extend([uid, cartao_id])
                            conn.execute(
                                f"UPDATE implantacao_cartoes_snapshot SET {', '.join(set_parts)} WHERE usuario_id = ? AND cartao_id = ?",
                                params_upd,
                            )
                    conn.commit()
                    flash("Fatura paga com sucesso! Saldo da conta atualizado.", "success")
                except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError):
                    conn.rollback()
                    log.exception("Erro ao registrar pagamento")
                    flash("Erro ao registrar pagamento. Tente novamente.", "danger")
            return redirect(url_for("contas.faturas", mes=mes))

        faturas_calc = []
        ciclo_expr = lanc_expr["ciclo_ref"]
        cartoes_implantados = cartoes_snapshot_map(conn, uid, contexto='contas:cartoes_snapshot')
        cartoes_rows = conn.execute(
            "SELECT c.*, ct.nome AS conta_nome, COALESCE(ct.saldo_atual,0) AS saldo_conta_pagamento FROM cartoes c LEFT JOIN contas ct ON ct.id = c.id_conta AND ct.usuario_id = c.usuario_id WHERE c.usuario_id = ? ORDER BY c.nome",
            (uid,),
        ).fetchall()
        qtd_implantadas = 0
        total_implantado_reais = 0.0
        for c in cartoes_rows:
            cd = dict(c)
            meio = f"cartao_{cd['id']}"
            raw_pendente_cent = int(conn.execute(
                f"SELECT COALESCE(SUM(valor), 0) AS total FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ? AND {ciclo_expr} = ? AND COALESCE({lanc_expr['realizado']},'SIM') = 'NAO'",
                (uid, meio, mes),
            ).fetchone()["total"] or 0)
            snapshot = cartoes_implantados.get(int(cd['id']))
            fatura_implantada_cent = fatura_aberta_snapshot_cartao(snapshot, mes, dia_fechamento=int(cd.get('dia_fechamento') or 1), dia_vencimento=int(cd.get('dia_vencimento') or 10), contexto='contas:faturas:lista_fatura_implantada')
            if raw_pendente_cent >= 0 and fatura_implantada_cent <= 0:
                continue

            qtd_pendentes = int(conn.execute(
                f"SELECT COUNT(*) AS total FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ? AND {ciclo_expr} = ? AND COALESCE({lanc_expr['realizado']},'SIM') = 'NAO'",
                (uid, meio, mes),
            ).fetchone()["total"] or 0)
            if fatura_implantada_cent > 0:
                qtd_implantadas += 1
                total_implantado_reais += _centavos_to_reais(fatura_implantada_cent, 0.0)
                qtd_pendentes += 1
            total_pendente = _centavos_to_reais(abs(min(raw_pendente_cent, 0)), 0.0) + _centavos_to_reais(fatura_implantada_cent, 0.0)
            cycle_info = _card_cycle_info(mes, int(cd["dia_fechamento"] or 1), int(cd["dia_vencimento"] or 10))
            saldo_conta = _centavos_to_reais(cd.get("saldo_conta_pagamento"), 0.0)
            cd.update({
                "mes_fatura": mes,
                "total_pendente": total_pendente,
                "id_conta_pagamento": cd["id_conta"],
                "conta_nome": cd.get("conta_nome") or "Sem conta vinculada",
                "saldo_conta_pagamento": saldo_conta,
                "qtd_pendentes": qtd_pendentes,
                "saldo_suficiente": bool(cd["id_conta"]) and saldo_conta >= total_pendente,
                "usa_snapshot_implantacao": fatura_implantada_cent > 0,
                "implantada_fatura_aberta": _centavos_to_reais(fatura_implantada_cent, 0.0),
            })
            cd.update(cycle_info)
            faturas_calc.append(cd)

        contas = [dict(c) for c in conn.execute("SELECT * FROM contas WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()]
        for c in contas:
            c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)

        pagamentos_recentes = [dict(r) for r in conn.execute(
            "SELECT pf.ano_mes, pf.data_pagamento, pf.valor, ca.nome AS cartao_nome, ct.nome AS conta_nome "
            "FROM pagamentos_fatura pf "
            "LEFT JOIN cartoes ca ON ca.id = pf.cartao_id AND ca.usuario_id = pf.usuario_id "
            "LEFT JOIN contas ct ON ct.id = pf.conta_id AND ct.usuario_id = pf.usuario_id "
            "WHERE pf.usuario_id = ? ORDER BY date(pf.data_pagamento) DESC, pf.id DESC LIMIT 10",
            (uid,),
        ).fetchall()]
        for pg in pagamentos_recentes:
            pg["valor"] = _centavos_to_reais(pg.get("valor"), 0.0)

        resumo = {
            "qtd_faturas": len(faturas_calc),
            "total_pendente": round(sum(float(f.get("total_pendente") or 0.0) for f in faturas_calc), 2),
            "contas_disponiveis": len(contas),
            "saldo_contas": round(sum(float(c.get("saldo_atual") or 0.0) for c in contas), 2),
            "qtd_implantadas": qtd_implantadas,
            "total_implantado": round(total_implantado_reais, 2),
        }
        return render_template("faturas.html", faturas=faturas_calc, contas=contas, mes=mes, resumo=resumo, pagamentos_recentes=pagamentos_recentes)


# =============================================================================
# IMPORTAÇÃO E TRANSFERÊNCIAS
# =============================================================================


@bp.route("/transferencias", methods=["GET", "POST"])
@login_required
def transferencias():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _, lanc_expr = _lancamentos_sql_ctx(conn, "contas:faturas")
        if request.method == "POST":
            origem = _safe_int(request.form.get("conta_origem") or request.form.get("origem"), 0)
            destino = _safe_int(request.form.get("conta_destino") or request.form.get("destino"), 0)
            if not origem or not destino:
                flash("Selecione contas válidas para realizar a transferência.", "warning")
                return redirect(url_for("contas.transferencias"))
            
            # BUGFIX: Impede transferência para a mesma conta (anulando o efeito e sujando o extrato).
            if origem == destino:
                flash("A conta de origem e destino não podem ser a mesma.", "warning")
                return redirect(url_for("contas.transferencias"))

            # BUGFIX SEC: Verifica que ambas as contas pertencem ao usuário (evita histórico poluído
            # e vazamento de nomes de contas de outros usuários via JOIN sem filtro de uid).
            conta_orig_ok = conn.execute("SELECT id FROM contas WHERE id = ? AND usuario_id = ?", (origem, uid)).fetchone()
            conta_dest_ok = conn.execute("SELECT id FROM contas WHERE id = ? AND usuario_id = ?", (destino, uid)).fetchone()
            if not conta_orig_ok or not conta_dest_ok:
                flash("Conta inválida para esta transferência.", "warning")
                return redirect(url_for("contas.transferencias"))

            valor = abs(_parse_centavos(request.form.get("valor")))
            if valor <= 0:  # BUG-006 FIX: bloqueia transferência de R$0,00
                flash("O valor da transferência deve ser maior que zero.", "warning")
                return redirect(url_for("contas.transferencias"))

            data_operacao = _safe_ymd(request.form.get("data")) or datetime.now().strftime("%Y-%m-%d")
            descricao = (request.form.get("descricao") or "").strip() or "Transferência entre contas"

            _ajustar_saldo_conta(conn, origem, -valor, uid); _ajustar_saldo_conta(conn, destino, +valor, uid)
            conn.execute(
                "INSERT INTO transferencias (data_competencia, valor, descricao, conta_origem, conta_destino, tag, usuario_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (data_operacao, valor, descricao, origem, destino, f"TRF-{uuid.uuid4().hex[:10]}", uid),
            )
            conn.commit()
            flash("Transferência realizada com sucesso!", "success")  # BUG-007 FIX
            return redirect(url_for("contas.transferencias"))
        
        contas = [dict(c) for c in conn.execute("SELECT * FROM contas WHERE usuario_id = ?", (uid,)).fetchall()]
        for c in contas:
            c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)
        
        contas_map = {c["id"]: c["nome"] for c in contas}
        historico = [dict(h) for h in conn.execute(
            "SELECT t.*, co.nome AS conta_origem_nome, cd.nome AS conta_destino_nome "
            "FROM transferencias t "
            "LEFT JOIN contas co ON co.id = t.conta_origem "
            "LEFT JOIN contas cd ON cd.id = t.conta_destino "
            "WHERE t.usuario_id = ? ORDER BY t.id DESC LIMIT 50",
            (uid,)
        ).fetchall()]
        for h in historico:
            h["valor"] = _centavos_to_reais(h.get("valor"), 0.0)
        today = datetime.now().strftime("%Y-%m-%d")
        return render_template("transferencias.html", contas=contas, historico=historico, today=today)


@bp.route("/desfazer_transferencia", methods=["POST"])
@login_required
def desfazer_transferencia():
    uid = int(current_user.id)
    transferencia_id = _safe_int(request.form.get("transferencia_id"), 0)
    if not transferencia_id:
        flash("Transferência inválida para desfazer.", "warning")
        return redirect(url_for("contas.transferencias"))
    with get_db_connection() as conn:
        trf = conn.execute("SELECT * FROM transferencias WHERE id = ? AND usuario_id = ?", (transferencia_id, uid)).fetchone()
        if trf:
            v = int(trf["valor"] or 0)
            _ajustar_saldo_conta(conn, int(trf["conta_origem"]), +v, uid)
            _ajustar_saldo_conta(conn, int(trf["conta_destino"]), -v, uid)
            conn.execute("DELETE FROM transferencias WHERE id = ? AND usuario_id = ?", (transferencia_id, uid))
            conn.commit()
        else:
            flash("Transferência não encontrada.", "warning")
    return redirect(url_for("contas.transferencias"))


# =============================================================================
# CONFIGURAÇÕES INICIAIS, CATEGORIAS E DEMAIS APIS
# =============================================================================


@bp.route("/deletar_conta/<int:id>", methods=["POST"])
@login_required
def deletar_conta(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        # FIX BUG-DELCONTA-001: Verificação proativa antes do DELETE
        conta = conn.execute("SELECT id, nome FROM contas WHERE id = ? AND usuario_id = ?", (id, uid)).fetchone()
        if not conta:
            flash("Conta não encontrada.", "warning")
            return redirect(url_for("config.index_contas"))

        # Verificar lançamentos vinculados
        qtd_lanc = int((conn.execute(
            "SELECT COUNT(*) AS c FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ?",
            (uid, f"conta_{id}"),
        ).fetchone() or {"c": 0})["c"] or 0)
        if qtd_lanc > 0:
            flash(f"Não é possível remover a conta '{conta['nome']}': há {qtd_lanc} lançamento(s) vinculado(s). Reatribua-os primeiro.", "warning")
            return redirect(url_for("config.index_contas"))

        # Verificar cartões vinculados
        qtd_cart = int((conn.execute(
            "SELECT COUNT(*) AS c FROM cartoes WHERE id_conta = ? AND usuario_id = ?",
            (id, uid),
        ).fetchone() or {"c": 0})["c"] or 0)
        if qtd_cart > 0:
            flash(f"Não é possível remover a conta '{conta['nome']}': há {qtd_cart} cartão(ões) vinculado(s). Reatribua-os primeiro.", "warning")
            return redirect(url_for("config.index_contas"))

        # Verificar transferências vinculadas
        qtd_trf = int((conn.execute(
            "SELECT COUNT(*) AS c FROM transferencias WHERE usuario_id = ? AND (conta_origem = ? OR conta_destino = ?)",
            (uid, id, id),
        ).fetchone() or {"c": 0})["c"] or 0)
        if qtd_trf > 0:
            flash(f"Não é possível remover a conta '{conta['nome']}': há {qtd_trf} transferência(s) vinculada(s).", "warning")
            return redirect(url_for("config.index_contas"))

        try:
            conn.execute("DELETE FROM implantacao_contas_snapshot WHERE usuario_id = ? AND conta_id = ?", (uid, id))
            conn.execute("DELETE FROM contas WHERE id = ? AND usuario_id = ?", (id, uid))
            conn.commit()
            flash("Conta removida com sucesso.", "success")
        except sqlite3.IntegrityError:
            conn.rollback()
            flash("Não é possível remover: esta conta ainda está em uso por outros registros.", "warning")
        except Exception as _e:
            conn.rollback()
            _log.error("[contas] Erro ao deletar conta id=%s uid=%s: %s", id, uid, _e)
            flash("Erro inesperado ao remover conta. Tente novamente.", "danger")
    return redirect(url_for("config.index_contas"))


@bp.route("/editar_conta/<int:id>", methods=["POST"])
@login_required
def editar_conta(id: int):
    uid = int(current_user.id)
    nome = (request.form.get("nome") or "").strip()
    if not nome:
        flash("Nome da conta não pode ser vazio.", "warning")
        return redirect(url_for("config.index_contas"))
    with get_db_connection() as conn:
        saldo_ini = _parse_centavos(request.form.get("saldo_inicial"))
        ok = conn.execute("SELECT id FROM contas WHERE id = ? AND usuario_id = ?", (id, uid)).fetchone()
        if not ok:
            flash("Conta não encontrada.", "warning")
            return redirect(url_for("config.index_contas"))
        
        conn.execute(
            "UPDATE contas SET nome = ?, saldo_inicial = ? WHERE id = ? AND usuario_id = ?",
            (nome, saldo_ini, id, uid),
        )
        
        # BUGFIX: Pegar o contexto do Modo Casa antes de recalcular o saldo.
        # Caso contrário, o saldo_atual ficará errado para contas com lançamentos compartilhados.
        _, _, modo_casa_eff, casa_id = _visao_where(conn, uid)
        casa_id_view = casa_id if modo_casa_eff else None
        
        today_ymd = date.today().strftime("%Y-%m-%d")
        novo_saldo_atual = _balance_conta_ate(conn, uid, id, today_ymd, casa_id_view)
        conn.execute(
            "UPDATE contas SET saldo_atual = ? WHERE id = ? AND usuario_id = ?",
            (int(novo_saldo_atual), id, uid),
        )
        conn.commit()
        flash("Conta atualizada com sucesso.", "success")
    return redirect(url_for("config.index_contas"))


@bp.route("/deletar_cartao/<int:id>", methods=["POST"])
@login_required
def deletar_cartao(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        # FIX BUG-DELCARTAO-001: Verificação proativa antes do DELETE
        cartao = conn.execute("SELECT id, nome FROM cartoes WHERE id = ? AND usuario_id = ?", (id, uid)).fetchone()
        if not cartao:
            flash("Cartão não encontrado.", "warning")
            return redirect(url_for("config.index_contas"))

        # Verificar lançamentos vinculados
        qtd_lanc = int((conn.execute(
            "SELECT COUNT(*) AS c FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ?",
            (uid, f"cartao_{id}"),
        ).fetchone() or {"c": 0})["c"] or 0)
        if qtd_lanc > 0:
            flash(f"Não é possível remover o cartão '{cartao['nome']}': há {qtd_lanc} lançamento(s) vinculado(s). Reatribua-os primeiro.", "warning")
            return redirect(url_for("config.index_contas"))

        # Verificar faturas pagas vinculadas
        qtd_fat = int((conn.execute(
            "SELECT COUNT(*) AS c FROM pagamentos_fatura WHERE cartao_id = ? AND usuario_id = ?",
            (id, uid),
        ).fetchone() or {"c": 0})["c"] or 0)
        if qtd_fat > 0:
            flash(f"Não é possível remover o cartão '{cartao['nome']}': há {qtd_fat} pagamento(s) de fatura vinculado(s).", "warning")
            return redirect(url_for("config.index_contas"))

        try:
            conn.execute("DELETE FROM implantacao_cartoes_snapshot WHERE usuario_id = ? AND cartao_id = ?", (uid, id))
            conn.execute("DELETE FROM cartoes WHERE id = ? AND usuario_id = ?", (id, uid))
            conn.commit()
            flash("Cartão removido com sucesso.", "success")
        except sqlite3.IntegrityError:
            conn.rollback()
            flash("Não é possível remover: este cartão ainda está em uso por outros registros.", "warning")
        except Exception as _e:
            conn.rollback()
            _log.error("[contas] Erro ao deletar cartão id=%s uid=%s: %s", id, uid, _e)
            flash("Erro inesperado ao remover cartão. Tente novamente.", "danger")
    return redirect(url_for("config.index_contas"))


@bp.route("/editar_cartao/<int:id>", methods=["POST"])
@login_required
def editar_cartao(id: int):
    uid = int(current_user.id)
    nome = (request.form.get("nome") or "").strip()
    if not nome:
        flash("Nome do cartão não pode ser vazio.", "warning")
        return redirect(url_for("config.index_contas"))
    with get_db_connection() as conn:
        ok = conn.execute("SELECT id FROM cartoes WHERE id = ? AND usuario_id = ?", (id, uid)).fetchone()
        if not ok:
            flash("Cartão não encontrado.", "warning")
            return redirect(url_for("config.index_contas"))
        limite = _parse_centavos(request.form.get("limite"))
        try:
            dia_fech = max(1, min(28, int(request.form.get("dia_fechamento") or 1)))
            dia_venc = max(1, min(28, int(request.form.get("dia_vencimento") or 10)))
            id_conta = int(request.form.get("id_conta") or 0)
        except (ValueError, TypeError):
            _log.warning('[contas] Erro silencioso em: id_conta = int(request.form.get(id_conta) or 0)')
            flash("Valores inválidos.", "warning")
            return redirect(url_for("config.index_contas"))
        conta_ok = conn.execute("SELECT id FROM contas WHERE id = ? AND usuario_id = ?", (id_conta, uid)).fetchone()
        if not conta_ok:
            flash("Conta inválida para vincular o cartão.", "warning")
            return redirect(url_for("config.index_contas"))
        conn.execute(
            "UPDATE cartoes SET nome = ?, limite = ?, dia_fechamento = ?, dia_vencimento = ?, id_conta = ? "
            "WHERE id = ? AND usuario_id = ?",
            (nome, limite, dia_fech, dia_venc, id_conta, id, uid),
        )
        conn.commit()
        flash("Cartão atualizado com sucesso.", "success")
    return redirect(url_for("config.index_contas"))


@bp.route("/exportar_relatorio")
@login_required
def exportar_relatorio():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _, lanc_expr = _lancamentos_sql_ctx(conn, "contas:exportar_relatorio", alias="l")
        # BUGFIX: Utiliza _visao_where para incluir lançamentos do Modo Casa na exportação,
        # garantindo que o Excel reflita o que o usuário vê em tela.
        where_sql, params, _, _ = _visao_where(conn, uid, alias="l")
        
        df_lanc = pd.read_sql_query(
            f"""
            SELECT
              l.data_competencia AS 'Data Competência',
              COALESCE({lanc_expr['data_pagamento']},'') AS 'Data Pagamento',
              COALESCE({lanc_expr['vencimento']},'') AS 'Vencimento',
              l.descricao AS 'Descrição',
              COALESCE({lanc_expr['cliente_fornecedor']},'') AS 'Fornecedor/Cliente',
              COALESCE(c.nome,'') AS 'Categoria',
              COALESCE(s.nome,'') AS 'Subcategoria',
              CASE
                WHEN l.meio_pagamento LIKE 'conta_%' THEN (SELECT nome FROM contas ct WHERE ct.usuario_id = l.usuario_id AND ('conta_'||ct.id)=l.meio_pagamento)
                WHEN l.meio_pagamento LIKE 'cartao_%' THEN (SELECT nome FROM cartoes ca WHERE ca.usuario_id = l.usuario_id AND ('cartao_'||ca.id)=l.meio_pagamento)
                ELSE l.meio_pagamento
              END AS 'Meio',
              COALESCE({lanc_expr['ano_mes_fatura']},'') AS 'Ano-Mês Fatura',
              COALESCE({lanc_expr['realizado']},'SIM') AS 'Realizado',
              l.valor AS 'Valor'
            FROM lancamentos l
            LEFT JOIN categorias c ON c.id = l.id_categoria
            LEFT JOIN subcategorias s ON s.id = l.id_subcategoria
            WHERE {where_sql}
            ORDER BY DATE({lanc_expr['date_ref']}) ASC, l.id ASC
            """,
            conn,
            params=params,
        )

        if "Valor" in df_lanc.columns:
            df_lanc["Valor"] = pd.to_numeric(df_lanc["Valor"], errors="coerce").fillna(0).astype("int64") / 100.0

        df_transf = pd.read_sql_query(
            """
            SELECT
              t.data_competencia AS 'Data',
              t.descricao AS 'Descrição',
              co.nome AS 'Conta Origem',
              cd.nome AS 'Conta Destino',
              t.valor AS 'Valor',
              COALESCE(t.tag,'') AS 'Tag'
            FROM transferencias t
            JOIN contas co ON co.id = t.conta_origem
            JOIN contas cd ON cd.id = t.conta_destino
            WHERE t.usuario_id = ?
            ORDER BY DATE(t.data_competencia) ASC, t.id ASC
            """,
            conn,
            params=[uid],
        )
        if "Valor" in df_transf.columns:
            df_transf["Valor"] = pd.to_numeric(df_transf["Valor"], errors="coerce").fillna(0).astype("int64") / 100.0

        df_faturas = pd.read_sql_query(
            """
            SELECT
              pf.ano_mes AS 'Ano-Mês',
              ca.nome AS 'Cartão',
              ct.nome AS 'Conta Pagamento',
              pf.valor AS 'Valor',
              pf.data_pagamento AS 'Data Pagamento',
              COALESCE(pf.tag,'') AS 'Tag'
            FROM pagamentos_fatura pf
            JOIN cartoes ca ON ca.id = pf.cartao_id
            JOIN contas ct ON ct.id = pf.conta_id
            WHERE pf.usuario_id = ?
            ORDER BY pf.ano_mes ASC, DATE(pf.data_pagamento) ASC, pf.id ASC
            """,
            conn,
            params=[uid],
        )
        if "Valor" in df_faturas.columns:
            df_faturas["Valor"] = pd.to_numeric(df_faturas["Valor"], errors="coerce").fillna(0).astype("int64") / 100.0
            
    df_lanc = sanitize_excel_dataframe(df_lanc)
    df_transf = sanitize_excel_dataframe(df_transf)
    df_faturas = sanitize_excel_dataframe(df_faturas)

    output = BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df_lanc.to_excel(writer, index=False, sheet_name="Lançamentos")
        df_transf.to_excel(writer, index=False, sheet_name="Transferências")
        df_faturas.to_excel(writer, index=False, sheet_name="Pagto Faturas")

        for name, df in [("Lançamentos", df_lanc), ("Transferências", df_transf), ("Pagto Faturas", df_faturas)]:
            try:
                ws = writer.sheets.get(name)
                if not ws:
                    continue
                for i, col in enumerate(df.columns, start=1):
                    max_len = max([len(str(col))] + [len(str(x)) for x in df[col].astype(str).head(200).tolist()])
                    ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = min(max(10, max_len + 2), 45)
                ws.freeze_panes = "A2"
            except Exception as _e:
                _log.warning('[contas] Erro em ws.freeze_panes = A2: %s', _e)
                log.warning('[contas] Erro silenciado (linha ~480): %s', _e)  # auto-logged
                pass
    output.seek(0)
    return send_file(output, download_name="Extrato.xlsx", as_attachment=True)

@bp.route("/api/qual-cartao", methods=["POST"])
@login_required
def qual_cartao():
    """Simulador 'Qual cartão usar?': considera data da compra, valor e limite disponível."""
    from flask import jsonify
    from flow_utils import calcular_melhor_cartao

    uid = int(current_user.id)
    try:
        data = request.get_json(silent=True) or {}
        data_compra = _safe_ymd(data.get("data_compra"))
        if not data_compra:
            dia_compra = _safe_int(data.get("dia_compra"), date.today().day, min_value=1, max_value=31)
            hoje = date.today()
            max_day = calendar.monthrange(hoje.year, hoje.month)[1]
            data_compra = date(hoje.year, hoje.month, min(dia_compra, max_day)).isoformat()
        valor_compra_cent = _parse_centavos(data.get("valor") or data.get("valor_compra") or 0)
        with get_db_connection() as conn:
            resultado = calcular_melhor_cartao(conn, uid, data_compra, max(0, valor_compra_cent))
        if not resultado:
            return jsonify({"ok": False, "mensagem": "Nenhum cartão cadastrado."})
        melhor = resultado[0]
        return jsonify({"ok": True, "cartoes": resultado, "melhor": melhor})
    except Exception as e:
        _log.warning("[contas] qual_cartao error: %s", e)
        return jsonify({"ok": False, "mensagem": "Não foi possível calcular o melhor cartão agora."})
