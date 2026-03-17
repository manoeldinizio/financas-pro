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
from common import _visao_where, _card_cycle_info, _balance_conta_ate, sanitize_excel_dataframe
from services import _ajustar_saldo_conta, _conta_id_from_meio, _cartao_id_from_meio, _parse_centavos, _centavos_to_reais, _safe_ymd, _calcular_ano_mes_fatura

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


@bp.route("/conta-cartao", methods=["GET"])
@login_required
def conta_cartao():
    uid = int(current_user.id)
    mes_raw = (request.args.get("mes") or "").strip()
    import re as _re
    if not _re.fullmatch(r"\d{4}-\d{2}", mes_raw):
        mes_raw = datetime.now().strftime("%Y-%m")
    mes = mes_raw
    y, m = [int(x) for x in mes.split("-")]
    dt_ini_prev = (datetime.strptime(f"{mes}-01", "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
    dt_fim = f"{mes}-{calendar.monthrange(y, m)[1]:02d}"

    with get_db_connection() as conn:
        _, _, modo_casa_eff, casa_id = _visao_where(conn, uid)
        casa_id_view = casa_id if modo_casa_eff else None

        contas = [dict(c) for c in conn.execute("SELECT * FROM contas WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()]
        for c in contas:
            c["saldo_inicial"] = _centavos_to_reais(c.get("saldo_inicial"), 0.0)
            c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)

        cartoes = [dict(c) for c in conn.execute("SELECT c.*, ct.nome as conta_nome FROM cartoes c JOIN contas ct ON ct.id = c.id_conta WHERE c.usuario_id = ? ORDER BY c.nome", (uid,)).fetchall()]
        for ca in cartoes:
            ca["limite"] = _centavos_to_reais(ca.get("limite"), 0.0)

        contas_view = []
        for c in contas:
            cid = int(c["id"])
            if casa_id_view:
                row_mov = conn.execute(
                    "SELECT COALESCE(SUM(CASE WHEN valor>0 THEN valor ELSE 0 END),0) AS entradas, "
                    "COALESCE(SUM(CASE WHEN valor<0 THEN valor ELSE 0 END),0) AS saidas "
                    "FROM lancamentos WHERE (usuario_id = ? OR (compartilhada = 1 AND casa_id = ?)) "
                    "AND meio_pagamento = ? AND COALESCE(realizado,'SIM') = 'SIM' "
                    "AND strftime('%Y-%m', COALESCE(data_pagamento, data_competencia)) = ?",
                    (uid, casa_id_view, f"conta_{cid}", mes)
                ).fetchone()
            else:
                row_mov = conn.execute(
                    "SELECT COALESCE(SUM(CASE WHEN valor>0 THEN valor ELSE 0 END),0) AS entradas, "
                    "COALESCE(SUM(CASE WHEN valor<0 THEN valor ELSE 0 END),0) AS saidas "
                    "FROM lancamentos WHERE usuario_id = ? "
                    "AND meio_pagamento = ? AND COALESCE(realizado,'SIM') = 'SIM' "
                    "AND strftime('%Y-%m', COALESCE(data_pagamento, data_competencia)) = ?",
                    (uid, f"conta_{cid}", mes)
                ).fetchone()

            # BUG-022 FIX: query única para transferências de entrada/saída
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
            entradas = _centavos_to_reais(row_mov["entradas"], 0.0) + _centavos_to_reais(trf_row["trf_entrada"], 0.0)
            saidas = abs(_centavos_to_reais(row_mov["saidas"], 0.0)) + _centavos_to_reais(trf_row["trf_saida"], 0.0) + _centavos_to_reais(pag_row["total"], 0.0)

            contas_view.append({
                "id": cid, "nome": c["nome"], "saldo_ini": _centavos_to_reais(_balance_conta_ate(conn, uid, cid, dt_ini_prev, casa_id_view), 0.0),
                "entradas": entradas, "saidas": saidas, "saldo_fim": _centavos_to_reais(_balance_conta_ate(conn, uid, cid, dt_fim, casa_id_view), 0.0),
                "saldo_atual": float(c["saldo_atual"] or 0.0), "compartilhada": int(c.get("compartilhada") or 0),
            })

        cartoes_view = []
        for ca in cartoes:
            meio = f"cartao_{ca['id']}"
            ciclo_expr = "COALESCE(ano_mes_ciclo, ano_mes_fatura, strftime('%Y-%m', data_competencia))"
            
            # Total do ciclo atual
            total_ciclo_cent = abs(int(conn.execute(f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ? AND {ciclo_expr} = ?", (uid, meio, mes)).fetchone()["total"] or 0))
            pendente_ciclo_cent = abs(int(conn.execute(f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ? AND {ciclo_expr} = ? AND COALESCE(realizado,'SIM') = 'NAO'", (uid, meio, mes)).fetchone()["total"] or 0))
            
            # BUGFIX: Limite disponível deve descontar o pendente GLOBAL (todos os meses em aberto) e não apenas o do mês atual.
            pendente_global_cent = abs(int(conn.execute(
                f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos "
                f"WHERE usuario_id = ? AND meio_pagamento = ? AND COALESCE(realizado,'SIM') = 'NAO'",
                (uid, meio)
            ).fetchone()["total"] or 0))

            total_ciclo = _centavos_to_reais(total_ciclo_cent, 0.0)
            pendente_ciclo = _centavos_to_reais(pendente_ciclo_cent, 0.0)
            pendente_global = _centavos_to_reais(pendente_global_cent, 0.0)
            
            pf = conn.execute("SELECT valor, data_pagamento FROM pagamentos_fatura WHERE usuario_id = ? AND cartao_id = ? AND ano_mes = ?", (uid, ca["id"], mes)).fetchone()

            cartoes_view.append({
                "id": ca["id"], "nome": ca["nome"], "conta_nome": ca["conta_nome"], "limite": float(ca["limite"] or 0.0),
                "total_ciclo": total_ciclo, "pendente": pendente_ciclo, "pago": max(0.0, total_ciclo - pendente_ciclo),
                "disponivel": max(0.0, float(ca["limite"] or 0.0) - pendente_global), "fechamento": int(ca["dia_fechamento"] or 1),
                "vencimento": int(ca["dia_vencimento"] or 10), "fatura_paga": bool(pf), "fatura_pago_valor": _centavos_to_reais(pf["valor"], 0.0) if pf else 0.0,
                "fatura_pago_data": pf["data_pagamento"] if pf else None,
            })

        return render_template("conta_cartao.html", mes=mes, contas=contas_view, cartoes=cartoes_view, app_version=APP_VERSION, hoje_dia=date.today().day)


@bp.route("/faturas", methods=["GET", "POST"])
@login_required
def faturas():
    uid = int(current_user.id)
    mes = request.args.get("mes") or datetime.now().strftime("%Y-%m")
    with get_db_connection() as conn:
        if request.method == "POST":
            cartao_id = _safe_int(request.form.get("id_cartao"), 0)
            conta_id = _safe_int(request.form.get("id_conta"), 0)
            mes_fatura = request.form.get("mes_fatura") or mes
            if not cartao_id or not conta_id:
                flash("Selecione um cartão e uma conta válidos para pagar a fatura.", "warning")
                return redirect(url_for("contas.faturas", mes=mes))
            data_pag   = _safe_ymd(request.form.get("data_pagamento"))
            meio       = f"cartao_{cartao_id}"

            # BUGFIX SEC: Verifica ownership de cartão e conta antes de prosseguir.
            if not conn.execute("SELECT id FROM cartoes WHERE id = ? AND usuario_id = ?", (cartao_id, uid)).fetchone():
                flash("Cartão inválido.", "warning")
                return redirect(url_for("contas.faturas", mes=mes))
            if not conn.execute("SELECT id FROM contas WHERE id = ? AND usuario_id = ?", (conta_id, uid)).fetchone():
                flash("Conta inválida.", "warning")
                return redirect(url_for("contas.faturas", mes=mes))

            ciclo_expr = "COALESCE(ano_mes_ciclo, ano_mes_fatura, strftime('%Y-%m', data_competencia))"
            
            # BUGFIX: Removido o abs() para lidar corretamente com faturas que possuem saldo líquido positivo (reembolsos maiores que despesas).
            total_real = int(
                conn.execute(
                    f"SELECT COALESCE(SUM(valor), 0) AS total "
                    f"FROM lancamentos "
                    f"WHERE usuario_id = ? "
                    f"  AND meio_pagamento = ? "
                    f"  AND {ciclo_expr} = ? "
                    f"  AND COALESCE(realizado,'SIM') = 'NAO'",
                    (uid, meio, mes_fatura)
                ).fetchone()["total"] or 0
            )

            ja_pago = conn.execute(
                "SELECT 1 FROM pagamentos_fatura "
                "WHERE cartao_id = ? AND ano_mes = ? AND usuario_id = ?",
                (cartao_id, mes_fatura, uid)
            ).fetchone()

            if ja_pago:
                flash("Esta fatura já foi paga anteriormente.", "warning")
            elif total_real == 0:
                flash("Nenhum lançamento pendente encontrado para este ciclo.", "info")
            else:
                try:
                    # Se total_real for negativo (despesa normal), ele reduzirá o saldo da conta.
                    # Se for positivo (reembolso), aumentará o saldo da conta.
                    _ajustar_saldo_conta(conn, conta_id, total_real, uid)
                    
                    conn.execute(
                        f"UPDATE lancamentos "
                        f"SET realizado = 'SIM', data_pagamento = ? "
                        f"WHERE usuario_id = ? "
                        f"  AND meio_pagamento = ? "
                        f"  AND {ciclo_expr} = ? "
                        f"  AND COALESCE(realizado,'SIM') = 'NAO'",
                        (data_pag, uid, meio, mes_fatura)
                    )
                    conn.execute(
                        "INSERT INTO pagamentos_fatura "
                        "(cartao_id, ano_mes, conta_id, valor, data_pagamento, tag, usuario_id) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (cartao_id, mes_fatura, conta_id, abs(total_real),
                         data_pag, f"FAT-{uuid.uuid4().hex[:10]}", uid)
                    )
                    conn.commit()
                    flash("Fatura paga com sucesso! Saldo da conta atualizado.", "success")
                except Exception as _e:
                    _log.warning('[contas] Erro em flash(Fatura paga com sucesso! Saldo da conta atua: %s', _e)
                    conn.rollback()
                    log.exception("Erro ao registrar pagamento")
                    flash("Erro ao registrar pagamento. Tente novamente.", "danger")
            return redirect(url_for("contas.faturas", mes=mes))
        
        faturas_calc = []
        ciclo_expr = "COALESCE(ano_mes_ciclo, ano_mes_fatura, strftime('%Y-%m', data_competencia))"
        for c in conn.execute("SELECT * FROM cartoes WHERE usuario_id = ?", (uid,)).fetchall():
            pendente = abs(_centavos_to_reais(conn.execute(f"SELECT COALESCE(SUM(valor), 0) AS total FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ? AND {ciclo_expr} = ? AND COALESCE(realizado,'SIM') = 'NAO'", (uid, f"cartao_{c['id']}", mes)).fetchone()["total"], 0.0))
            if pendente > 0:
                cd = dict(c); cd.update({"mes_fatura": mes, "total_pendente": pendente, "id_conta_pagamento": c["id_conta"]}); cd.update(_card_cycle_info(mes, int(c["dia_fechamento"] or 1), int(c["dia_vencimento"] or 10)))
                faturas_calc.append(cd)

        contas = [dict(c) for c in conn.execute("SELECT * FROM contas WHERE usuario_id = ?", (uid,)).fetchall()]
        for c in contas:
            c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)
        return render_template("faturas.html", faturas=faturas_calc, contas=contas, mes=mes)


# =============================================================================
# IMPORTAÇÃO E TRANSFERÊNCIAS
# =============================================================================


@bp.route("/transferencias", methods=["GET", "POST"])
@login_required
def transferencias():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        if request.method == "POST":
            origem = _safe_int(request.form.get("conta_origem"), 0)
            destino = _safe_int(request.form.get("conta_destino"), 0)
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
            _ajustar_saldo_conta(conn, origem, -valor, uid); _ajustar_saldo_conta(conn, destino, +valor, uid)
            conn.execute("INSERT INTO transferencias (data_competencia, valor, descricao, conta_origem, conta_destino, tag, usuario_id) VALUES (?, ?, ?, ?, ?, ?, ?)", (_safe_ymd(request.form.get("data")), valor, request.form.get("descricao"), origem, destino, f"TRF-{uuid.uuid4().hex[:10]}", uid))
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
    with get_db_connection() as conn:
        try:
            conn.execute("DELETE FROM contas WHERE id = ? AND usuario_id = ?", (id, int(current_user.id)))
            conn.commit()
            flash("Conta removida com sucesso.", "success")
        except sqlite3.IntegrityError:
            _log.warning('[contas] Erro silencioso em: flash(Conta removida com sucesso., success)')
            flash("Não é possível remover: esta conta está em uso por lançamentos ou faturas.", "warning")
        except Exception as _e:
            _log.warning('[contas] Erro em flash(Não é possível remover: esta conta está em u: %s', _e)
            log.error("[contas] Erro ao deletar conta id=%s: %s", id, _e)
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
    with get_db_connection() as conn:
        try:
            conn.execute("DELETE FROM cartoes WHERE id = ? AND usuario_id = ?", (id, int(current_user.id)))
            conn.commit()
            flash("Cartão removido com sucesso.", "success")
        except sqlite3.IntegrityError:
            _log.warning('[contas] Erro silencioso em: flash(Cartão removido com sucesso., success)')
            flash("Não é possível remover: este cartão possui lançamentos ou faturas vinculadas.", "warning")
        except Exception as _e:
            _log.warning('[contas] Erro em flash(Não é possível remover: este cartão possui l: %s', _e)
            log.error("[contas] Erro ao deletar cartão id=%s: %s", id, _e)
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
        # BUGFIX: Utiliza _visao_where para incluir lançamentos do Modo Casa na exportação,
        # garantindo que o Excel reflita o que o usuário vê em tela.
        where_sql, params, _, _ = _visao_where(conn, uid, alias="l")
        
        df_lanc = pd.read_sql_query(
            f"""
            SELECT
              l.data_competencia AS 'Data Competência',
              COALESCE(l.data_pagamento,'') AS 'Data Pagamento',
              COALESCE(l.vencimento,'') AS 'Vencimento',
              l.descricao AS 'Descrição',
              COALESCE(l.cliente_fornecedor,'') AS 'Fornecedor/Cliente',
              COALESCE(c.nome,'') AS 'Categoria',
              COALESCE(s.nome,'') AS 'Subcategoria',
              CASE
                WHEN l.meio_pagamento LIKE 'conta_%' THEN (SELECT nome FROM contas ct WHERE ct.usuario_id = l.usuario_id AND ('conta_'||ct.id)=l.meio_pagamento)
                WHEN l.meio_pagamento LIKE 'cartao_%' THEN (SELECT nome FROM cartoes ca WHERE ca.usuario_id = l.usuario_id AND ('cartao_'||ca.id)=l.meio_pagamento)
                ELSE l.meio_pagamento
              END AS 'Meio',
              COALESCE(l.ano_mes_fatura,'') AS 'Ano-Mês Fatura',
              COALESCE(l.realizado,'SIM') AS 'Realizado',
              l.valor AS 'Valor'
            FROM lancamentos l
            LEFT JOIN categorias c ON c.id = l.id_categoria
            LEFT JOIN subcategorias s ON s.id = l.id_subcategoria
            WHERE {where_sql}
            ORDER BY DATE(COALESCE(l.data_pagamento,l.data_competencia)) ASC, l.id ASC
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
    """F1 - Simulador 'Qual cartão usar?': dado dia da compra, retorna melhor cartão."""
    from flask import jsonify
    uid = current_user.id
    try:
        data = request.get_json(silent=True) or {}
        dia_compra = int(data.get("dia_compra") or 1)
        with get_db_connection() as conn:
            cartoes = conn.execute(
                "SELECT id, nome, limite, dia_fechamento, dia_vencimento FROM cartoes WHERE usuario_id=? ORDER BY nome",
                (uid,)
            ).fetchall()
        if not cartoes:
            return jsonify({"ok": False, "mensagem": "Nenhum cartão cadastrado."})
        from datetime import date, timedelta
        import calendar
        hoje = date.today()
        ano, mes = hoje.year, hoje.month
        # Calcula para cada cartão: dias até vencimento a partir do dia da compra
        resultado = []
        for c in cartoes:
            df = int(c["dia_fechamento"])
            dv = int(c["dia_vencimento"])
            # Determina qual fatura pega a compra
            if dia_compra <= df:
                # Compra entra na fatura que fecha esse mês
                mes_venc = mes if dv > df else (mes + 1 if mes < 12 else 1)
                ano_venc = ano if mes_venc >= mes else ano + 1
            else:
                # Compra entra na fatura do mês seguinte
                prox_mes = mes + 1 if mes < 12 else 1
                prox_ano = ano if prox_mes > 1 else ano + 1
                fecha_prox = min(df, calendar.monthrange(prox_ano, prox_mes)[1])
                mes_venc = prox_mes if dv > fecha_prox else (prox_mes + 1 if prox_mes < 12 else 1)
                ano_venc = prox_ano if mes_venc >= prox_mes else prox_ano + 1
            max_day = calendar.monthrange(ano_venc, mes_venc)[1]
            venc_date = date(ano_venc, mes_venc, min(dv, max_day))
            compra_date = date(ano, mes, min(dia_compra, calendar.monthrange(ano, mes)[1]))
            dias_prazo = (venc_date - compra_date).days
            resultado.append({
                "id": c["id"],
                "nome": c["nome"],
                "limite": round(c["limite"] / 100, 2) if c["limite"] else 0,
                "dia_fechamento": df,
                "dia_vencimento": dv,
                "vencimento_data": venc_date.strftime("%d/%m/%Y"),
                "dias_prazo": dias_prazo,
            })
        resultado.sort(key=lambda x: -x["dias_prazo"])
        melhor = resultado[0] if resultado else None
        return jsonify({"ok": True, "cartoes": resultado, "melhor": melhor})
    except Exception as e:
        _log.warning("[contas] qual_cartao error: %s", e)
        return jsonify({"ok": False, "mensagem": str(e)})
