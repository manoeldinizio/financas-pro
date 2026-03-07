from __future__ import annotations

from datetime import datetime, date

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection
from settings import APP_VERSION
from common import _visao_where, gerar_recorrentes_do_mes, _validar_categoria_subcategoria
from services import _parse_centavos, _centavos_to_reais, _normalizar_valor_por_categoria

bp = Blueprint("patrimonio", __name__)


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
                        elif cl == "variável" or cl == "variavel": total_variavel += val
                    elif t == "divida": total_dividas += sd
                    elif t == "projeto": total_reserva += acum
                contas = conn.execute("SELECT saldo_atual FROM contas WHERE usuario_id = ?", (uid,)).fetchall()
                saldo_contas = sum(int(c["saldo_atual"] or 0) for c in contas)
                pl = saldo_contas + total_bens + total_investimentos + total_reserva - total_dividas
                conn.execute(
                    "INSERT INTO patrimonio_snapshots (usuario_id, ano_mes, total_bens, total_investimentos, total_reserva, total_dividas, saldo_contas, patrimonio_liquido, total_fixa, total_variavel) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(usuario_id, ano_mes) DO UPDATE SET "
                    "total_bens=excluded.total_bens, total_investimentos=excluded.total_investimentos, total_reserva=excluded.total_reserva, total_dividas=excluded.total_dividas, saldo_contas=excluded.saldo_contas, patrimonio_liquido=excluded.patrimonio_liquido, total_fixa=excluded.total_fixa, total_variavel=excluded.total_variavel",
                    (uid, ano_mes, total_bens, total_investimentos, total_reserva, total_dividas, saldo_contas, pl, total_fixa, total_variavel)
                )
                conn.commit()
                flash(f"Snapshot de {ano_mes} salvo com sucesso!", "success")
            return redirect(url_for("patrimonio.patrimonio_ultimate"))
        
        # GET: Listagem e Preparação dos Dados
        rows = conn.execute("SELECT * FROM patrimonio WHERE usuario_id = ? ORDER BY id DESC", (uid,)).fetchall()
        bens, investimentos, dividas, projetos = [], [], [], []
        
        # Variáveis matemáticas para criar o objeto 'resumo' do HTML
        total_bens = total_investimentos = total_dividas = total_reserva = total_fixa = total_variavel = 0
        
        for r in rows:
            d = dict(r)
            
            # Somatórios em centavos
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

            # Conversão dos itens individuais para Reais para a tabela renderizar bonitinho
            d["valor"] = _centavos_to_reais(val, 0.0)
            d["acumulado"] = _centavos_to_reais(acum, 0.0)
            d["saldo_devedor"] = _centavos_to_reais(sd, 0.0)
            
            if t == "bem": bens.append(d)
            elif t == "investimento": investimentos.append(d)
            elif t == "divida": dividas.append(d)
            elif t == "projeto": projetos.append(d)
        
        # Vai buscar o saldo das contas para somar aos ativos globais
        contas = conn.execute("SELECT saldo_atual FROM contas WHERE usuario_id = ?", (uid,)).fetchall()
        saldo_contas = sum(int(c["saldo_atual"] or 0) for c in contas)
        
        # Monta a estrutura de dados RESUMO que o HTML exige
        ativos_cents = saldo_contas + total_bens + total_investimentos + total_reserva
        passivos_cents = total_dividas
        liquido_cents = ativos_cents - passivos_cents
        
        total_inv_cents = total_fixa + total_variavel
        pct_var = (total_variavel / total_inv_cents * 100.0) if total_inv_cents > 0 else 0.0
        
        resumo = {
            "ativos": _centavos_to_reais(ativos_cents, 0.0),
            "passivos": _centavos_to_reais(passivos_cents, 0.0),
            "liquido": _centavos_to_reais(liquido_cents, 0.0),
            "fixa": _centavos_to_reais(total_fixa, 0.0),
            "variavel": _centavos_to_reais(total_variavel, 0.0),
            "pct_variavel": pct_var
        }
        
        snaps = conn.execute("SELECT * FROM patrimonio_snapshots WHERE usuario_id = ? ORDER BY ano_mes DESC LIMIT 12", (uid,)).fetchall()
        
        # Retorna injetando a variável resumo no HTML!
        return render_template("patrimonio.html", bens=bens, investimentos=investimentos, dividas=dividas, projetos=projetos, resumo=resumo, snapshots=[dict(s) for s in snaps], app_version=APP_VERSION)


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
    with get_db_connection() as conn:
        if request.method == "POST":
            acao = request.form.get("acao")
            if acao == "add":
                id_cat_raw = request.form.get("id_categoria")
                id_sub_raw = request.form.get("id_subcategoria")
                id_categoria, id_subcategoria = _validar_categoria_subcategoria(conn, uid, id_cat_raw, id_sub_raw)
                valor_centavos = _normalizar_valor_por_categoria(conn, id_categoria, _parse_centavos(request.form.get("valor")))
                conn.execute(
                    "INSERT INTO recorrentes (usuario_id, descricao, valor, id_categoria, id_subcategoria, meio_pagamento, dia_vencimento, ativo) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                    (uid, request.form.get("descricao"), valor_centavos, id_categoria, id_subcategoria, request.form.get("meio_pagamento"), int(request.form.get("dia_vencimento") or 1))
                )
                mes_atual = datetime.now().strftime("%Y-%m")
                gerar_recorrentes_do_mes(conn, uid, mes_atual)
                conn.commit()
                flash("Assinatura/Recorrente adicionada.", "success")
            return redirect(url_for("patrimonio.recorrentes"))
        
        rows = conn.execute(
            "SELECT r.*, c.nome AS cat_nome, c.tipo AS cat_tipo "
            "FROM recorrentes r LEFT JOIN categorias c ON r.id_categoria = c.id "
            "WHERE r.usuario_id = ? ORDER BY r.dia_vencimento ASC", (uid,)
        ).fetchall()
        recs = []
        for r in rows:
            d = dict(r)
            d["valor"] = _centavos_to_reais(d.get("valor"), 0.0)
            recs.append(d)
        
        categorias = conn.execute("SELECT id, nome, tipo FROM categorias WHERE (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 ORDER BY tipo, nome", (uid,)).fetchall()
        contas = conn.execute("SELECT id, nome FROM contas WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()
        cartoes = conn.execute("SELECT id, nome FROM cartoes WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()
        
        return render_template("recorrentes.html", recorrentes=recs, categorias=[dict(c) for c in categorias], contas=[dict(c) for c in contas], cartoes=[dict(c) for c in cartoes], app_version=APP_VERSION)


@bp.route("/deletar_recorrente/<int:id>", methods=["POST"])
@login_required
def deletar_recorrente(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        # FIX SEC-003: Impede exclusão destrutiva do histórico!
        # Antes o sistema apagava TODOS os lançamentos passados ligados a essa assinatura.
        execucoes = conn.execute(
            "SELECT lancamento_id FROM recorrentes_execucoes WHERE recorrente_id = ? AND usuario_id = ?",
            (id, uid)
        ).fetchall()
        
        for ex in execucoes:
            lanc_id = ex["lancamento_id"]
            lanc = conn.execute(
                "SELECT meio_pagamento, valor, realizado FROM lancamentos WHERE id = ? AND usuario_id = ?",
                (lanc_id, uid)
            ).fetchone()
            
            # Só remove o lançamento se ele ainda for PENDENTE (no futuro)
            if lanc and str(lanc["realizado"] or "SIM").upper() == "NAO":
                conn.execute("DELETE FROM lancamentos WHERE id = ? AND usuario_id = ?", (lanc_id, uid))
                
        # Remove a assinatura em si e limpa as execuções associadas
        conn.execute("DELETE FROM recorrentes WHERE id = ? AND usuario_id = ?", (id, uid))
        conn.execute("DELETE FROM recorrentes_execucoes WHERE recorrente_id = ? AND usuario_id = ?", (id, uid))
        conn.commit()
        
        flash("Assinatura removida. Lançamentos pendentes foram cancelados, mas seu histórico passado foi mantido intacto.", "success")
        
    return redirect(url_for("patrimonio.recorrentes"))