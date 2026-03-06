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
            elif acao == "update":
                conn.execute(
                    "UPDATE patrimonio SET valor=?, acumulado=?, saldo_devedor=?, classe_investimento=?, prazo_projeto=?, ano_alvo=?, data_atualizacao=? WHERE id=? AND usuario_id=?",
                    (
                        _parse_centavos(request.form.get("valor")), _parse_centavos(request.form.get("acumulado")), _parse_centavos(request.form.get("saldo_devedor")),
                        request.form.get("classe_investimento"), request.form.get("prazo_projeto"), request.form.get("ano_alvo"),
                        date.today().strftime("%Y-%m-%d"), int(request.form.get("id")), uid
                    )
                )
            elif acao == "snapshot":
                ano_mes = request.form.get("ano_mes")
                if ano_mes:
                    itens = conn.execute("SELECT * FROM patrimonio WHERE usuario_id = ?", (uid,)).fetchall()
                    ativos = sum(int(r["valor"] or 0) for r in itens if str(r["tipo"]).lower() not in ["divida", "projeto"])
                    passivos = sum(abs(int(r["saldo_devedor"] or r["valor"] or 0)) for r in itens if str(r["tipo"]).lower() == "divida")
                    liquido = int(ativos) - int(passivos)
                    fixa = sum(int(r["valor"] or 0) for r in itens if str(r["classe_investimento"]) == "Fixa")
                    variavel = sum(int(r["valor"] or 0) for r in itens if str(r["classe_investimento"]) == "Variável")
                    pct_var = (float(variavel) / float(fixa + variavel) * 100.0) if (fixa + variavel) > 0 else 0.0
                    
                    existe = conn.execute("SELECT id FROM patrimonio_snapshots WHERE usuario_id = ? AND ano_mes = ?", (uid, ano_mes)).fetchone()
                    if existe:
                        conn.execute("UPDATE patrimonio_snapshots SET total_ativos=?, total_passivos=?, patrimonio_liquido=?, total_fixa=?, total_variavel=?, pct_variavel=? WHERE id=?", (ativos, passivos, liquido, fixa, variavel, pct_var, existe["id"]))
                    else:
                        conn.execute("INSERT INTO patrimonio_snapshots (usuario_id, ano_mes, total_ativos, total_passivos, patrimonio_liquido, total_fixa, total_variavel, pct_variavel) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (uid, ano_mes, ativos, passivos, liquido, fixa, variavel, pct_var))
            
            conn.commit()
            return redirect(url_for("patrimonio.patrimonio_ultimate"))
        
        itens_rows = conn.execute("SELECT * FROM patrimonio WHERE usuario_id = ? ORDER BY id DESC", (uid,)).fetchall()
        itens = [dict(r) for r in itens_rows]
        for it in itens:
            it["valor"] = _centavos_to_reais(it.get("valor"), 0.0)
            it["acumulado"] = _centavos_to_reais(it.get("acumulado"), 0.0)
            it["saldo_devedor"] = _centavos_to_reais(it.get("saldo_devedor"), 0.0)

        ativos = sum(float(r["valor"]) for r in itens if str(r["tipo"]).lower() not in ["divida", "projeto"])
        passivos = sum(abs(float(r.get("saldo_devedor") or r.get("valor") or 0.0)) for r in itens if str(r["tipo"]).lower() == "divida")
        liquido = ativos - passivos

        fixa = sum(float(r["valor"]) for r in itens if str(r.get("classe_investimento")) == "Fixa")
        variavel = sum(float(r["valor"]) for r in itens if str(r.get("classe_investimento")) == "Variável")
        pct_var = (variavel / (fixa + variavel) * 100.0) if (fixa + variavel) > 0 else 0.0

        resumo = {"ativos": ativos, "passivos": passivos, "liquido": liquido, "fixa": fixa, "variavel": variavel, "pct_variavel": pct_var}

        snaps_rows = conn.execute("SELECT * FROM patrimonio_snapshots WHERE usuario_id = ? ORDER BY ano_mes DESC LIMIT 12", (uid,)).fetchall()
        snaps = [dict(s) for s in snaps_rows]
        for s in snaps:
            s["total_ativos"] = _centavos_to_reais(s.get("total_ativos"), 0.0)
            s["total_passivos"] = _centavos_to_reais(s.get("total_passivos"), 0.0)
            s["patrimonio_liquido"] = _centavos_to_reais(s.get("patrimonio_liquido"), 0.0)
            s["total_fixa"] = _centavos_to_reais(s.get("total_fixa"), 0.0)
            s["total_variavel"] = _centavos_to_reais(s.get("total_variavel"), 0.0)

        return render_template("patrimonio.html", itens=itens, snaps=snaps, resumo=resumo, app_version=APP_VERSION)


@bp.route("/add_patrimonio", methods=["POST"])
@login_required
def add_patrimonio():
    uid = int(current_user.id)
    tipo = (request.form.get("tipo_patrimonio") or "bem").strip()
    descricao = (request.form.get("descricao") or "").strip()
    instituicao = (request.form.get("instituicao") or "").strip()

    if tipo == "projeto":
        meta = _parse_centavos(request.form.get("meta") or request.form.get("valor"), 0)
        acumulado = _parse_centavos(request.form.get("acumulado"), 0)
        valor = meta
    else:
        valor = _parse_centavos(request.form.get("valor"), 0)
        acumulado = 0

    with get_db_connection() as conn:
        conn.execute(
            "INSERT INTO patrimonio (tipo, descricao, instituicao, valor, acumulado, usuario_id) VALUES (?, ?, ?, ?, ?, ?)",
            (tipo, descricao, instituicao, valor, acumulado, uid),
        )
        conn.commit()
    return redirect(url_for("dashboard.dashboard"))


@bp.route("/del_patrimonio/<tipo>/<int:id>", methods=["POST"])
@login_required
def del_patrimonio(tipo: str, id: int):
    with get_db_connection() as conn: conn.execute("DELETE FROM patrimonio WHERE id = ? AND usuario_id = ?", (id, int(current_user.id))); conn.commit()
    return redirect(url_for("dashboard.dashboard"))


@bp.route("/projetos/salvar", methods=["POST"])
@login_required
def salvar_progresso_projetos():
    uid = int(current_user.id)
    mes_atual = (request.form.get("mes") or request.args.get("mes") or datetime.now().strftime("%Y-%m"))
    with get_db_connection() as conn:
        projetos = conn.execute("SELECT id FROM patrimonio WHERE tipo = 'projeto' AND usuario_id = ?", (uid,)).fetchall()
        for p in projetos:
            pid = int(p["id"])
            acumulado = request.form.get(f"acumulado_{pid}")
            meta = request.form.get(f"meta_{pid}")
            if acumulado is None and meta is None: continue
            acum_v = None if acumulado is None or str(acumulado).strip() == "" else _parse_centavos(acumulado, 0)
            meta_v = None if meta is None or str(meta).strip() == "" else _parse_centavos(meta, 0)
            conn.execute("UPDATE patrimonio SET acumulado = COALESCE(?, acumulado), valor = COALESCE(?, valor) WHERE id = ? AND usuario_id = ?", (acum_v, meta_v, pid, uid))
        conn.commit()
    return redirect(url_for("dashboard.dashboard", mes=mes_atual))


@bp.route("/recorrentes", methods=["GET", "POST"])
@login_required
def recorrentes():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        if request.method == "POST":
            id_cat_raw = request.form.get("id_categoria") or None
            sub_raw = request.form.get("id_subcategoria") or None
            id_cat, sub_id = _validar_categoria_subcategoria(conn, uid, id_cat_raw, sub_raw)

            conn.execute(
                "INSERT INTO recorrentes (descricao, valor, dia_vencimento, meio_pagamento, id_categoria, id_subcategoria, usuario_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    (request.form.get("descricao") or "").strip(),
                    _normalizar_valor_por_categoria(conn, id_cat, _parse_centavos(request.form.get("valor"))),
                    int(request.form.get("dia_vencimento") or 1),
                    request.form.get("meio_pagamento"),
                    id_cat,
                    sub_id,
                    uid,
                ),
            )
            # FIX BUG-1: Após inserir recorrente, gera imediatamente o lançamento
            # no mês atual para que apareça nos lançamentos sem precisar esperar
            # o próximo acesso ao dashboard.
            mes_atual = datetime.now().strftime("%Y-%m")
            try:
                criados = gerar_recorrentes_do_mes(conn, uid, mes_atual)
                if criados:
                    flash(f"{criados} lançamento(s) gerado(s) para o mês atual ({mes_atual}).", "info")
            except Exception:
                pass
            conn.commit()
            flash("Assinatura registrada com sucesso.", "success")
            return redirect(url_for("patrimonio.recorrentes"))

        recorrentes_out = conn.execute(
            """
            SELECT r.*, c.nome AS cat_nome, c.tipo AS cat_tipo, s.nome AS sub_nome
              FROM recorrentes r
              LEFT JOIN categorias c ON c.id = r.id_categoria
              LEFT JOIN subcategorias s ON s.id = r.id_subcategoria
             WHERE r.usuario_id = ?
             ORDER BY r.id DESC
            """,
            (uid,),
        ).fetchall()

        contas = conn.execute("SELECT id, nome FROM contas WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()
        cartoes = conn.execute("SELECT id, nome FROM cartoes WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()
        categorias = conn.execute(
            "SELECT id, nome, tipo FROM categorias WHERE (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 ORDER BY tipo, nome",
            (uid,),
        ).fetchall()

        out = []
        for r in recorrentes_out:
            d = dict(r)
            d["valor"] = _centavos_to_reais(d.get("valor"), 0.0)
            meio = str(d.get("meio_pagamento") or "")
            d["meio_tipo"] = "Conta Bancária" if meio.startswith("conta_") else ("Cartão" if meio.startswith("cartao_") else "Outro")
            out.append(d)

        return render_template(
            "recorrentes.html",
            recorrentes=out,
            contas=[dict(c) for c in contas],
            cartoes=[dict(c) for c in cartoes],
            categorias=[dict(c) for c in categorias],
        )


@bp.route("/deletar_recorrente/<int:id>", methods=["POST"])
@login_required
def deletar_recorrente(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        # FIX BUG-2: Ao cancelar a assinatura, remove também os lançamentos
        # pendentes (não realizados) gerados por ela no mês atual, para que
        # a exclusão se propague em todos os locais do sistema.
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
            if lanc and str(lanc["realizado"] or "SIM").upper() == "NAO":
                # Lançamento pendente: remove sem afetar saldo
                conn.execute("DELETE FROM lancamentos WHERE id = ? AND usuario_id = ?", (lanc_id, uid))
            elif lanc and str(lanc["realizado"] or "SIM").upper() == "SIM":
                # Lançamento já realizado: estorna o saldo da conta, se aplicável
                from services import _conta_id_from_meio, _ajustar_saldo_conta
                meio = str(lanc["meio_pagamento"] or "")
                conta_id = _conta_id_from_meio(meio)
                if conta_id:
                    _ajustar_saldo_conta(conn, conta_id, -int(lanc["valor"] or 0), uid)
                conn.execute("DELETE FROM lancamentos WHERE id = ? AND usuario_id = ?", (lanc_id, uid))
        conn.execute("DELETE FROM recorrentes WHERE id = ? AND usuario_id = ?", (id, uid))
        conn.commit()
        flash("Assinatura cancelada e lançamentos associados removidos.", "info")
    return redirect(url_for("patrimonio.recorrentes"))
