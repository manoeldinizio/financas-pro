from __future__ import annotations

import logging
_log = logging.getLogger(__name__)

from datetime import datetime, date, timedelta

import regex

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection, _ensure_user_config
from settings import APP_VERSION
from common import _visao_where, _fetch_categorias_com_subs, _validar_categoria_subcategoria
from services import _parse_centavos, _centavos_to_reais, _add_months, _apply_regras, _sugerir_categoria_por_historico

bp = Blueprint("config", __name__)


def _safe_int(value, default: int, *, min_value: int | None = None, max_value: int | None = None) -> int:
    try:
        result = int(str(value).strip())
    except (TypeError, ValueError):
        result = int(default)
    if min_value is not None:
        result = max(min_value, result)
    if max_value is not None:
        result = min(max_value, result)
    return result


@bp.route("/configuracoes", methods=["GET", "POST"])
@login_required
def index():
    """Redireciona para a página de configurações principal.
    Mantido por compatibilidade com links antigos.
    """
    return redirect(url_for("config.config"), code=301)


@bp.route("/configuracoes/contas", methods=["GET", "POST"])
@login_required
def index_contas():
    """Página de configuração inicial de contas e cartões."""
    uid = int(current_user.id)
    with get_db_connection() as conn:
        if request.method == "POST":
            tipo = (request.form.get("tipo_form") or "").strip()

            if tipo == "conta":
                nome = (request.form.get("nome") or "").strip()
                if not nome:
                    flash("Informe o nome da conta.", "warning")
                    return redirect(url_for("config.index_contas"))

                # FIX UX-003: Prevenir contas duplicadas
                existe = conn.execute("SELECT id FROM contas WHERE lower(nome) = ? AND usuario_id = ?", (nome.lower(), uid)).fetchone()
                if existe:
                    flash(f"Você já possui uma conta chamada '{nome}'.", "warning")
                    return redirect(url_for("config.index_contas"))

                saldo_ini = _parse_centavos(request.form.get("saldo_inicial"))
                conn.execute(
                    "INSERT INTO contas (nome, saldo_inicial, saldo_atual, usuario_id) VALUES (?, ?, ?, ?)",
                    (nome, saldo_ini, saldo_ini, uid),
                )

            elif tipo == "cartao":
                nome_cartao = (request.form.get("nome_cartao") or "").strip()
                if not nome_cartao:
                    flash("Informe o nome do cartão.", "warning")
                    return redirect(url_for("config.index_contas"))

                # FIX UX-003: Prevenir cartões duplicados
                existe_cartao = conn.execute("SELECT id FROM cartoes WHERE lower(nome) = ? AND usuario_id = ?", (nome_cartao.lower(), uid)).fetchone()
                if existe_cartao:
                    flash(f"Você já possui um cartão chamado '{nome_cartao}'.", "warning")
                    return redirect(url_for("config.index_contas"))

                limite = _parse_centavos(request.form.get("limite"))

                try:
                    dia_fech = int(request.form.get("dia_fechamento") or 1)
                except Exception:
                    _log.warning('[config] Erro silencioso em: dia_fech = int(request.form.get(dia_fechamento) or')
                    dia_fech = 1
                try:
                    dia_venc = int(request.form.get("dia_vencimento") or 10)
                except Exception:
                    _log.warning('[config] Erro silencioso em: dia_venc = int(request.form.get(dia_vencimento) or')
                    dia_venc = 10

                # Evita valores fora do padrão (ciclos de cartão geralmente até 28 por causa de fevereiro)
                dia_fech = max(1, min(dia_fech, 28))
                dia_venc = max(1, min(dia_venc, 28))

                try:
                    id_conta = int(request.form.get("id_conta") or 0)
                except Exception:
                    _log.warning('[config] Erro silencioso em: id_conta = int(request.form.get(id_conta) or 0)')
                    id_conta = 0

                ok = conn.execute("SELECT id FROM contas WHERE id = ? AND usuario_id = ?", (id_conta, uid)).fetchone()
                if not ok:
                    flash("Conta inválida para vincular o cartão.", "warning")
                    return redirect(url_for("config.index_contas"))

                conn.execute(
                    "INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id) VALUES (?, ?, ?, ?, ?, ?)",
                    (nome_cartao, limite, dia_fech, dia_venc, id_conta, uid),
                )

            else:
                flash("Ação inválida.", "warning")
                return redirect(url_for("config.index_contas"))

            conn.commit()
            return redirect(url_for("config.index_contas"))
        
        contas = [dict(c) for c in conn.execute("SELECT * FROM contas WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()]
        for c in contas:
            c["saldo_inicial"] = _centavos_to_reais(c.get("saldo_inicial"), 0.0)
            c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)

        cartoes = [dict(c) for c in conn.execute("SELECT * FROM cartoes WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()]
        for ca in cartoes:
            ca["limite"] = _centavos_to_reais(ca.get("limite"), 0.0)

        return render_template("index.html", contas=contas, cartoes=cartoes)


@bp.route("/categorias", methods=["GET", "POST"])
@login_required
def categorias():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        if request.method == "POST":
            tipo_form = (request.form.get("tipo_form") or "").strip()

            if tipo_form == "categoria":
                nome = (request.form.get("nome") or "").strip()
                tipo = (request.form.get("tipo") or "").strip()
                if not nome:
                    flash("Informe o nome da categoria.", "warning")
                    return redirect(url_for("config.categorias"))
                if tipo not in ("Receita", "Despesa"):
                    flash("Tipo inválido. Use Receita ou Despesa.", "warning")
                    return redirect(url_for("config.categorias"))

                conn.execute(
                    "INSERT INTO categorias (nome, tipo, usuario_id) VALUES (?, ?, ?)",
                    (nome, tipo, uid),
                )

            elif tipo_form == "subcategoria":
                nome_sub = (request.form.get("nome_sub") or "").strip()
                if not nome_sub:
                    flash("Informe o nome da subcategoria.", "warning")
                    return redirect(url_for("config.categorias"))

                cat_id, _ = _validar_categoria_subcategoria(conn, uid, request.form.get("id_categoria"), None)
                if not cat_id:
                    flash("Categoria inválida para criar subcategoria.", "warning")
                    return redirect(url_for("config.categorias"))

                conn.execute(
                    "INSERT INTO subcategorias (nome, id_categoria, usuario_id) VALUES (?, ?, ?)",
                    (nome_sub, int(cat_id), uid),
                )

            else:
                flash("Ação inválida.", "warning")
                return redirect(url_for("config.categorias"))

            conn.commit()
            return redirect(url_for("config.categorias"))
        
        categorias = conn.execute("SELECT * FROM categorias WHERE (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 ORDER BY tipo, nome", (uid,)).fetchall()
        subcategorias = conn.execute("SELECT s.*, c.nome as cat_nome, c.tipo FROM subcategorias s JOIN categorias c ON s.id_categoria = c.id WHERE (s.usuario_id = ? OR s.usuario_id IS NULL) AND COALESCE(s.ativo,1)=1 ORDER BY c.nome, s.nome", (uid,)).fetchall()
        return render_template("categorias.html", categorias=[dict(c) for c in categorias], subcategorias=[dict(s) for s in subcategorias])


@bp.route("/api/subcategorias/<int:id_cat>")
@login_required
def api_subcategorias(id_cat: int):
    with get_db_connection() as conn: return jsonify([dict(s) for s in conn.execute("SELECT id, nome FROM subcategorias WHERE id_categoria = ? AND (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 ORDER BY nome", (id_cat, int(current_user.id))).fetchall()])


@bp.route("/api/fornecedores")
@login_required
def api_fornecedores():
    with get_db_connection() as conn: return jsonify([r["nome"] for r in conn.execute("SELECT DISTINCT COALESCE(cliente_fornecedor,'') AS nome FROM lancamentos WHERE usuario_id = ? AND cliente_fornecedor IS NOT NULL AND cliente_fornecedor LIKE ? ORDER BY nome LIMIT 20", (int(current_user.id), f"%{(request.args.get('q') or '').strip()}%")).fetchall() if r["nome"]])


@bp.route("/api/sugerir_categoria")
@login_required
def api_sugerir_categoria():
    """API unificada de sugestão de categoria.

    Estratégia em cascata:
    1. Tenta regras de categorização cadastradas pelo usuário (_apply_regras).
    2. Se não encontrar, usa heurística por histórico (_sugerir_categoria_por_historico).

    Resposta: {regra_id, id_categoria, id_subcategoria, nome_categoria, confianca}
    """
    uid = int(current_user.id)
    descricao  = (request.args.get("descricao")  or "").strip()
    fornecedor = (request.args.get("fornecedor") or "").strip()
    valor_str  = (request.args.get("valor")      or "0").strip()

    try:
        valor_cents = int(float(valor_str.replace(",", ".")) * 100)
    except Exception:
        _log.warning('[config] Erro silencioso em: valor_cents = int(float(valor_str.replace(,, .)) *')
        valor_cents = 0

    with get_db_connection() as conn:
        # 1ª tentativa: regras manuais
        regra_id, cat_id, sub_id = _apply_regras(conn, uid, descricao, fornecedor)

        nome_categoria = None
        confianca      = None

        if cat_id:
            # Enriquecer com nome da categoria
            row = conn.execute(
                "SELECT nome FROM categorias WHERE id = ?", (cat_id,)
            ).fetchone()
            nome_categoria = row["nome"] if row else None
            confianca      = 1.0  # regra manual = confiança máxima
        else:
            # 2ª tentativa: heurística por histórico
            sugestao = _sugerir_categoria_por_historico(conn, uid, descricao, valor_cents)
            if sugestao:
                cat_id         = sugestao.get("id_categoria")
                nome_categoria = sugestao.get("nome_categoria")
                confianca      = sugestao.get("confianca")

    return jsonify({
        "regra_id":       regra_id,
        "id_categoria":   cat_id,
        "id_subcategoria": sub_id,
        "nome_categoria": nome_categoria,
        "confianca":      confianca,
    })


@bp.route("/deletar_subcategoria/<int:id>", methods=["POST"])
@login_required
def deletar_subcategoria(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        # FIX DB-002: Soft delete em vez de hard delete para não apagar o
        # histórico dos lançamentos antigos (evita ON DELETE SET NULL).
        cat = conn.execute(
            "SELECT id, usuario_id FROM subcategorias WHERE id = ? AND usuario_id = ?",
            (id, uid)
        ).fetchone()
        if not cat:
            flash("Subcategoria não encontrada ou sem permissão para remover.", "warning")
            return redirect(url_for("config.categorias"))
        
        conn.execute("UPDATE subcategorias SET ativo = 0 WHERE id = ? AND usuario_id = ?", (id, uid))
        conn.commit()
        flash("Subcategoria desativada. Histórico de lançamentos mantido.", "info")
    return redirect(url_for("config.categorias"))


@bp.route("/deletar_categoria/<int:id>", methods=["POST"])
@login_required
def deletar_categoria(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        cat = conn.execute(
            "SELECT id, usuario_id FROM categorias WHERE id = ? AND usuario_id = ?",
            (id, uid)
        ).fetchone()
        if not cat:
            flash("Categoria não encontrada ou sem permissão para remover.", "warning")
            return redirect(url_for("config.categorias"))
        # Desativa a categoria (preserva histórico dos lançamentos)
        conn.execute("UPDATE categorias SET ativo = 0 WHERE id = ? AND usuario_id = ?", (id, uid))
        # Desativa também todas as subcategorias filhas do usuário
        conn.execute("UPDATE subcategorias SET ativo = 0 WHERE id_categoria = ? AND (usuario_id = ? OR usuario_id IS NULL)", (id, uid))
        conn.commit()
        flash("Categoria desativada. Lançamentos antigos preservados.", "info")
    return redirect(url_for("config.categorias"))


@bp.route("/config", methods=["GET", "POST"])
@login_required
def config():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        cfg = _ensure_user_config(conn, uid)
        if request.method == "POST":
            # ── IA (Assistente) ───────────────────────────────────────────────
            ai_provider = (request.form.get("ai_provider") or "off").strip().lower()
            if ai_provider not in ("off", "openai", "gemini", "local", "anthropic"):
                ai_provider = "off"
            ai_scope = (request.form.get("ai_scope") or "aggregates").strip().lower()
            if ai_scope not in ("aggregates", "transactions_last_30", "transactions_last_90"):
                ai_scope = "aggregates"
            ai_model = (request.form.get("ai_model") or "").strip()
            if len(ai_model) > 80:
                ai_model = ai_model[:80]

            conn.execute(
                "UPDATE configuracoes SET reserva_meses=?, incluir_pendentes_orcamento=?, alerta_vencimentos_dias=?, alerta_orcamento_pct=?, alerta_limite_cartao_pct=?, importar_auto_criar=?, importar_inverter_sinal=?, importar_cartao_pendente=?, ai_habilitada=?, ai_provider=?, ai_model=?, ai_scope=?, tema_cor=?, notif_semanal=?, moeda_padrao=? WHERE usuario_id=?",
                (
                    _safe_int(request.form.get("reserva_meses") or cfg.get("reserva_meses", 6), 6, min_value=1, max_value=36),
                    1 if request.form.get("incluir_pendentes_orcamento") else 0,
                    _safe_int(request.form.get("alerta_vencimentos_dias") or cfg.get("alerta_vencimentos_dias", 7), 7, min_value=1, max_value=60),
                    _safe_int(request.form.get("alerta_orcamento_pct") or cfg.get("alerta_orcamento_pct", 90), 90, min_value=1, max_value=200),
                    _safe_int(request.form.get("alerta_limite_cartao_pct") or cfg.get("alerta_limite_cartao_pct", 85), 85, min_value=1, max_value=200),
                    1 if request.form.get("importar_auto_criar") else 0,
                    1 if request.form.get("importar_inverter_sinal") else 0,
                    1 if request.form.get("importar_cartao_pendente") else 0,
                    1 if request.form.get("ai_habilitada") else 0,
                    ai_provider,
                    ai_model,
                    ai_scope,
                    (request.form.get("tema_cor") or cfg.get("tema_cor", "coral")).strip()[:20],
                    1 if request.form.get("notif_semanal") else 0,
                    (request.form.get("moeda_padrao") or cfg.get("moeda_padrao", "BRL")).strip()[:3].upper(),
                    uid
                )
            )
            conn.commit()
            from flask import session as _sess
            _sess.pop(f"tema_cor_{uid}", None)
            flash("Configurações salvas!", "success")
            return redirect(url_for("config.config"))

        m1 = (date.today().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        last3 = [m1, _add_months(m1 + "-01", -1)[:7], _add_months(m1 + "-01", -2)[:7]]
        
        # FIX CALC-001: Usa a mesma inteligência do dashboard para data base
        date_expr = "COALESCE(data_pagamento, data_competencia)"
        rows = conn.execute(f"SELECT strftime('%Y-%m', {date_expr}) AS ym, COALESCE(SUM(valor),0) AS total FROM lancamentos WHERE usuario_id = ? AND valor < 0 AND COALESCE(realizado,'SIM') = 'SIM' AND strftime('%Y-%m', {date_expr}) IN (?, ?, ?) GROUP BY ym", (uid, last3[0], last3[1], last3[2])).fetchall()
        media = sum(abs(_centavos_to_reais(r["total"], 0.0)) for r in rows) / 3.0 if rows else 0.0
        alvo = media * int(cfg.get("reserva_meses", 6))
        atual = _centavos_to_reais(conn.execute("SELECT COALESCE(SUM(COALESCE(acumulado,0)),0) AS total FROM patrimonio WHERE usuario_id = ? AND (lower(tipo) IN ('reserva','projeto') OR lower(descricao) LIKE '%reserva%')", (uid,)).fetchone()["total"], 0.0)

        casa = conn.execute(
            "SELECT ca.id, ca.nome, ca.codigo FROM casas ca JOIN usuarios u ON u.casa_id = ca.id WHERE u.id = ?",
            (uid,)
        ).fetchone()
        membros = []
        if casa:
            membros = conn.execute("SELECT nome, email FROM usuarios WHERE casa_id = ? ORDER BY nome", (casa["id"],)).fetchall()

        return render_template("config.html", cfg=cfg, media_despesas=media, reserva_alvo=alvo, reserva_atual=atual, reserva_pct=(atual/alvo*100.0) if alvo > 0 else 0.0, app_version=APP_VERSION, casa=(dict(casa) if casa else None), membros=[dict(m) for m in membros])


@bp.route("/regras", methods=["GET", "POST"])
@login_required
def regras():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        if request.method == "POST":
            acao = (request.form.get("acao") or "add").strip()
            if acao == "add":
                padrao = (request.form.get("padrao") or "").strip()
                if not padrao:
                    flash("Informe o padrão da regra.", "warning")
                    return redirect(url_for("config.regras"))
                id_cat_raw = request.form.get("id_categoria") or None
                sub_raw = request.form.get("id_subcategoria") or None
                id_cat, sub_id = _validar_categoria_subcategoria(conn, uid, id_cat_raw, sub_raw)

                operador = (request.form.get("operador") or "contains").strip()
                if operador == "regex":
                    if len(padrao) > 200:
                        flash("Regex muito longa (máx. 200 caracteres).", "warning")
                        return redirect(url_for("config.regras"))
                    try:
                        regex.compile(padrao, flags=regex.IGNORECASE)
                    except Exception:
                        _log.warning('[config] Erro silencioso em: regex.compile(padrao, flags=regex.IGNORECASE)')
                        flash("Regex inválida. Revise o padrão.", "warning")
                        return redirect(url_for("config.regras"))

                conn.execute(
                    "INSERT INTO regras_categorizacao (usuario_id, prioridade, campo, operador, padrao, id_categoria, id_subcategoria, ativo) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        uid,
                        _safe_int(request.form.get("prioridade") or 100, 100),
                        (request.form.get("campo") or "descricao").strip(),
                        operador,
                        padrao,
                        id_cat,
                        sub_id,
                        1 if request.form.get("ativo") else 0,
                    ),
                )
                flash("Regra criada!", "success")
            elif acao == "delete":
                conn.execute("DELETE FROM regras_categorizacao WHERE id = ? AND usuario_id = ?", (_safe_int(request.form.get("id") or 0, 0), uid))
                flash("Regra removida.", "info")
            conn.commit()
            return redirect(url_for("config.regras"))
        
        regras_rows = conn.execute("SELECT * FROM regras_categorizacao WHERE usuario_id = ? ORDER BY prioridade ASC, id ASC", (uid,)).fetchall()
        categorias = conn.execute("SELECT id, nome, tipo FROM categorias WHERE (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 ORDER BY tipo, nome", (uid,)).fetchall()
        
        return render_template("regras.html", regras=[dict(r) for r in regras_rows], categorias=[dict(c) for c in categorias], app_version=APP_VERSION)


# ── NOVO v21: API para reordenar regras via Drag-and-Drop ──────────────────
@bp.route("/api/regras/reordenar", methods=["POST"])
@login_required
def api_reordenar_regras():
    """Recebe nova ordem das regras e atualiza prioridades no banco."""
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    ordens = data.get("ordens", [])
    if not ordens:
        return jsonify({"ok": False, "error": "ordens obrigatório"}), 400
    with get_db_connection() as conn:
        for item in ordens:
            try:
                rid = int(item["id"])
                pri = int(item["prioridade"])
                conn.execute(
                    "UPDATE regras_categorizacao SET prioridade = ? WHERE id = ? AND usuario_id = ?",
                    (pri, rid, uid)
                )
            except (KeyError, ValueError, TypeError):
                _log.warning('[config] Erro silencioso em: )')
                continue
        conn.commit()
    return jsonify({"ok": True, "updated": len(ordens)})