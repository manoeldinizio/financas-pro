"""
FinançasPro - Categorias e Subcategorias Module

This module handles category and subcategory management:
- CRUD operations for categorias
- CRUD operations for subcategorias
- Category ordering and sorting
- Auto-categorization settings and suggestions
"""
from __future__ import annotations

import logging
_log = logging.getLogger(__name__)

from datetime import datetime, date, timedelta

import regex

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection, _ensure_user_config
from common import _visao_where, _fetch_categorias_com_subs, _fetch_categorias_visiveis, _fetch_subcategorias_visiveis, _validar_categoria_subcategoria
from services import _parse_centavos, _centavos_to_reais, _sugerir_categoria_por_historico, _normalizar_valor_por_categoria, _apply_regras
from services_v21_additions import sugerir_categoria_alta_confianca, sugerir_operacao_financeira, construir_meta_sugestao
from ai_services import categorizar_lote
from taxonomy import category_match_key, canonicalize_category_name, canonicalize_subcategory_name, subcategory_match_key

bp = Blueprint("config_categorias", __name__, url_prefix="/config")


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

                nome = canonicalize_category_name(tipo, nome)
                tipo_key, nome_key = category_match_key(tipo, nome)
                existentes = [dict(r) for r in conn.execute(
                    "SELECT id, nome, tipo, usuario_id, COALESCE(ativo,1) AS ativo FROM categorias WHERE tipo = ? AND (usuario_id = ? OR usuario_id IS NULL)",
                    (tipo, uid),
                ).fetchall()]
                match = next((r for r in existentes if category_match_key(r.get("tipo"), r.get("nome")) == (tipo_key, nome_key)), None)
                if match and int(match.get("ativo") or 1) == 1:
                    flash(f"A categoria '{match.get('nome')}' já existe.", "warning")
                    return redirect(url_for("config.categorias"))
                if match and int(match.get("usuario_id") or 0) == uid:
                    conn.execute("UPDATE categorias SET nome = ?, ativo = 1 WHERE id = ? AND usuario_id = ?", (nome, int(match["id"]), uid))
                    flash("Categoria reativada e padronizada com sucesso.", "success")
                else:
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

                cat_row = conn.execute("SELECT id, nome, tipo FROM categorias WHERE id = ?", (int(cat_id),)).fetchone()
                nome_sub = canonicalize_subcategory_name(cat_row["tipo"], cat_row["nome"], nome_sub)
                _, _, sub_key = subcategory_match_key(cat_row["tipo"], cat_row["nome"], nome_sub)
                existentes = [dict(r) for r in conn.execute(
                    "SELECT s.id, s.nome, s.usuario_id, COALESCE(s.ativo,1) AS ativo, c.nome AS cat_nome, c.tipo AS cat_tipo FROM subcategorias s JOIN categorias c ON c.id = s.id_categoria WHERE s.id_categoria = ? AND (s.usuario_id = ? OR s.usuario_id IS NULL)",
                    (int(cat_id), uid),
                ).fetchall()]
                match = next((r for r in existentes if subcategory_match_key(r.get("cat_tipo"), r.get("cat_nome"), r.get("nome"))[2] == sub_key), None)
                if match and int(match.get("ativo") or 1) == 1:
                    flash(f"A subcategoria '{match.get('nome')}' já existe nesta categoria.", "warning")
                    return redirect(url_for("config.categorias"))
                if match and int(match.get("usuario_id") or 0) == uid:
                    conn.execute("UPDATE subcategorias SET nome = ?, ativo = 1 WHERE id = ? AND usuario_id = ?", (nome_sub, int(match["id"]), uid))
                    flash("Subcategoria reativada e padronizada com sucesso.", "success")
                else:
                    conn.execute(
                        "INSERT INTO subcategorias (nome, id_categoria, usuario_id) VALUES (?, ?, ?)",
                        (nome_sub, int(cat_id), uid),
                    )

            else:
                flash("Ação inválida.", "warning")
                return redirect(url_for("config.categorias"))

            conn.commit()
            return redirect(url_for("config.categorias"))
        
        categorias = _fetch_categorias_visiveis(conn, uid)
        subs_by_cat = _fetch_subcategorias_visiveis(conn, uid, categorias)
        subcategorias = []
        for cat in categorias:
            for sub in subs_by_cat.get(int(cat["id"]), []):
                item = dict(sub)
                item["cat_nome"] = cat.get("nome") or ""
                item["tipo"] = cat.get("tipo") or ""
                subcategorias.append(item)
        return render_template("categorias.html", categorias=[dict(c) for c in categorias], subcategorias=subcategorias)


@bp.route("/api/subcategorias/<int:id_cat>")
@login_required
def api_subcategorias(id_cat: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        categorias = _fetch_categorias_visiveis(conn, uid)
        subs_by_cat = _fetch_subcategorias_visiveis(conn, uid, categorias)
        return jsonify(subs_by_cat.get(int(id_cat), []))


@bp.route("/api/fornecedores")
@login_required
def api_fornecedores():
    with get_db_connection() as conn: return jsonify([r["nome"] for r in conn.execute("SELECT DISTINCT COALESCE(cliente_fornecedor,'') AS nome FROM lancamentos WHERE usuario_id = ? AND cliente_fornecedor IS NOT NULL AND cliente_fornecedor LIKE ? ORDER BY nome LIMIT 20", (int(current_user.id), f"%{(request.args.get('q') or '').strip()}%")).fetchall() if r["nome"]])


def _tipo_lancamento_para_categoria(tipo_lancamento: str) -> str | None:
    tipo = str(tipo_lancamento or '').strip().lower()
    if tipo in {'receita', 'entrada'}:
        return 'Receita'
    if tipo in {'gasto', 'despesa', 'parcelado', 'assinatura', 'fixo', 'saida'}:
        return 'Despesa'
    return None


def _categoria_compativel_com_tipo(conn, cat_id: int | None, tipo_lancamento: str = '') -> bool:
    if not cat_id:
        return False
    tipo_esperado = _tipo_lancamento_para_categoria(tipo_lancamento)
    if not tipo_esperado:
        return True
    try:
        row = conn.execute(
            "SELECT tipo FROM categorias WHERE id = ? AND COALESCE(ativo,1)=1",
            (int(cat_id),),
        ).fetchone()
        tipo_real = str((row['tipo'] if row else '') or '').strip()
        return not tipo_real or tipo_real == tipo_esperado
    except Exception:
        return True


def _resolver_nomes_categoria(conn, cat_id: int | None, sub_id: int | None = None) -> tuple[str | None, str | None]:
    if not cat_id:
        return None, None
    row = conn.execute(
        "SELECT c.nome AS cat_nome, s.nome AS sub_nome FROM categorias c LEFT JOIN subcategorias s ON s.id = ? WHERE c.id = ?",
        (sub_id, cat_id),
    ).fetchone()
    if not row:
        return None, None
    return row['cat_nome'], row['sub_nome']


def _inferir_subcategoria_por_historico(conn, uid: int, descricao: str, cat_id: int | None) -> int | None:
    if not cat_id or not descricao:
        return None
    desc_norm = regex.sub(r'[^a-z0-9 ]', ' ', str(descricao).lower()).strip()
    palavras_busca = {p for p in desc_norm.split() if len(p) >= 3}
    if not palavras_busca:
        return None
    try:
        rows = conn.execute(
            """SELECT id_subcategoria, COUNT(*) AS freq, lower(descricao) AS desc_lower
               FROM lancamentos
               WHERE usuario_id = ?
                 AND id_categoria = ?
                 AND id_subcategoria IS NOT NULL
                 AND date(data_competencia) >= date('now','-365 day')
               GROUP BY id_subcategoria, lower(descricao)
               ORDER BY freq DESC
               LIMIT 300""",
            (uid, int(cat_id)),
        ).fetchall()
    except Exception:
        return None

    melhor_sub = None
    melhor_score = 0.0
    suporte_total = 0.0
    scores = {}
    for row in rows:
        desc_hist = regex.sub(r'[^a-z0-9 ]', ' ', str(row['desc_lower'] or '').lower()).strip()
        palavras_hist = {p for p in desc_hist.split() if len(p) >= 3}
        if not palavras_hist:
            continue
        inter = palavras_busca & palavras_hist
        if not inter:
            continue
        jaccard = len(inter) / max(1, len(palavras_busca | palavras_hist))
        freq = max(1, int(row['freq'] or 0))
        score = jaccard * min(1.8, 0.8 + (freq * 0.12))
        if score < 0.18:
            continue
        sub = int(row['id_subcategoria'])
        scores[sub] = scores.get(sub, 0.0) + score
        suporte_total += score
        if scores[sub] > melhor_score:
            melhor_score = scores[sub]
            melhor_sub = sub
    if melhor_sub and suporte_total > 0 and (melhor_score / suporte_total) >= 0.52:
        return melhor_sub
    return None


def _sugerir_categoria_por_ia(conn, uid: int, descricao: str, valor_cents: int, cfg: dict, tipo_lancamento: str = '') -> dict:
    texto = str(descricao or '').strip()
    if not texto:
        return {}
    tipo_preferido = _tipo_lancamento_para_categoria(tipo_lancamento)
    valor_assinado = abs(int(valor_cents or 0))
    if tipo_preferido != 'Receita':
        valor_assinado = -valor_assinado
    resultado = categorizar_lote(
        conn,
        uid,
        [{'id': -1, 'descricao': texto, 'valor': valor_assinado}],
        cfg,
        tipo_preferido=tipo_preferido,
    )
    sug = next((s for s in (resultado.get('sugestoes') or []) if int(s.get('id') or 0) == -1), None)
    if not sug:
        return {}
    cat_id = sug.get('id_categoria')
    sub_id = sug.get('id_subcategoria')
    if not _categoria_compativel_com_tipo(conn, cat_id, tipo_lancamento):
        return {}
    if cat_id and not sub_id:
        sub_id = _inferir_subcategoria_por_historico(conn, uid, texto, cat_id)
    cat_nome, sub_nome = _resolver_nomes_categoria(conn, cat_id, sub_id)
    return {
        'id_categoria': cat_id,
        'id_subcategoria': sub_id,
        'nome_categoria': cat_nome or sug.get('cat_nome'),
        'nome_subcategoria': sub_nome or sug.get('sub_nome'),
        'confianca': 0.76,
        'fonte_categoria': 'ia',
        'auto_aprovavel': False,
        'convergencia_categoria': None,
        'evidencias_categoria': None,
    }


@bp.route("/api/sugerir_categoria", methods=["GET", "POST"])
@login_required
def api_sugerir_categoria():
    """API unificada de sugestão de categoria/subcategoria.

    Estratégia em cascata:
    1. Regras manuais do usuário.
    2. Aprendizado por feedback + histórico de alta confiança.
    3. Histórico mais permissivo para pré-preenchimento.
    4. IA como fallback compartilhado.

    Resposta: {regra_id, id_categoria, id_subcategoria, nome_categoria, nome_subcategoria,
               confianca, fonte_categoria, auto_aprovavel}
    """
    uid = int(current_user.id)
    payload = request.get_json(silent=True) if request.method == "POST" else None
    if not isinstance(payload, dict):
        payload = request.form if request.method == "POST" and request.form else request.args

    descricao = str(payload.get("descricao") or "").strip()
    fornecedor = str(payload.get("fornecedor") or "").strip()
    valor_str = str(payload.get("valor") or "0").strip()
    meio = str(payload.get("meio_pagamento") or payload.get("meio") or "").strip()
    tipo_lancamento = str(payload.get("tipo_lancamento") or payload.get("tipo") or "").strip().lower()

    try:
        valor_cents = _parse_centavos(valor_str)
    except Exception:
        _log.warning('[config] Falha ao converter valor para sugestão operacional: %r', valor_str)
        valor_cents = 0

    texto_busca = " ".join(p for p in [descricao, fornecedor] if p).strip()
    sugestao = None
    regra_id = None

    with get_db_connection() as conn:
        regra_id, cat_id, sub_id = _apply_regras(conn, uid, descricao, fornecedor)
        if cat_id and not _categoria_compativel_com_tipo(conn, cat_id, tipo_lancamento):
            regra_id, cat_id, sub_id = None, None, None

        nome_categoria = None
        nome_subcategoria = None
        confianca = None
        fonte_categoria = None
        auto_aprovavel = False

        if cat_id:
            if not sub_id:
                sub_id = _inferir_subcategoria_por_historico(conn, uid, texto_busca or descricao, cat_id)
            nome_categoria, nome_subcategoria = _resolver_nomes_categoria(conn, cat_id, sub_id)
            confianca = 1.0
            fonte_categoria = "regra"
            auto_aprovavel = True
        else:
            sugestao = sugerir_categoria_alta_confianca(conn, uid, texto_busca, valor_cents, limiar=0.95, meio_pagamento=meio)
            if sugestao and not _categoria_compativel_com_tipo(conn, sugestao.get("id_categoria"), tipo_lancamento):
                sugestao = None
            if not sugestao:
                sugestao = sugerir_categoria_alta_confianca(conn, uid, texto_busca, valor_cents, limiar=0.78, meio_pagamento=meio)
                if sugestao and not _categoria_compativel_com_tipo(conn, sugestao.get("id_categoria"), tipo_lancamento):
                    sugestao = None
                if sugestao:
                    sugestao["auto_aprovavel"] = bool(sugestao.get("auto_aprovavel")) and float(sugestao.get("confianca") or 0) >= 0.9
                    sugestao["fonte_categoria"] = sugestao.get("fonte_categoria") or "historico"
            if not sugestao and texto_busca:
                cfg = _ensure_user_config(conn, uid)
                sugestao = _sugerir_categoria_por_ia(conn, uid, texto_busca, valor_cents, cfg, tipo_lancamento)

            if sugestao:
                cat_id = sugestao.get("id_categoria")
                sub_id = sugestao.get("id_subcategoria")
                if cat_id and not sub_id:
                    sub_id = _inferir_subcategoria_por_historico(conn, uid, texto_busca, cat_id)
                nome_categoria, nome_subcategoria = _resolver_nomes_categoria(conn, cat_id, sub_id)
                nome_categoria = nome_categoria or sugestao.get("nome_categoria")
                nome_subcategoria = nome_subcategoria or sugestao.get("nome_subcategoria")
                confianca = sugestao.get("confianca")
                fonte_categoria = sugestao.get("fonte_categoria") or "historico"
                auto_aprovavel = bool(sugestao.get("auto_aprovavel"))

        operacao = sugerir_operacao_financeira(
            conn, uid, descricao or fornecedor, fornecedor=fornecedor, valor_centavos=valor_cents, limiar=0.9
        ) or {}

    sugestao_categoria = {
        "id_categoria": cat_id,
        "id_subcategoria": sub_id,
        "nome_categoria": nome_categoria,
        "nome_subcategoria": nome_subcategoria,
        "trilha_categoria": " › ".join([p for p in [nome_categoria, nome_subcategoria] if p]),
        "confianca": confianca,
        "fonte_categoria": fonte_categoria,
        "auto_aprovavel": auto_aprovavel,
        "convergencia_categoria": (sugestao.get("convergencia_categoria") if sugestao else None),
        "evidencias_categoria": (sugestao.get("evidencias_categoria") if sugestao else None),
    }
    meta = construir_meta_sugestao(sugestao_categoria, operacao)

    return jsonify({
        "regra_id": regra_id,
        "tipo_lancamento": tipo_lancamento,
        **sugestao_categoria,
        "sugestao_meio_pagamento": operacao.get("sugestao_meio_pagamento"),
        "rotulo_meio_pagamento": operacao.get("rotulo_meio_pagamento"),
        "periodicidade_recorrencia": operacao.get("periodicidade_recorrencia"),
        "debito_automatico": bool(operacao.get("debito_automatico")),
        "eh_transferencia": bool(operacao.get("eh_transferencia")),
        "transferencia_motivo": operacao.get("transferencia_motivo"),
        "conta_origem_sugerida": operacao.get("conta_origem_sugerida"),
        "confianca_operacional": operacao.get("confianca_operacional"),
        "fonte_operacional": operacao.get("fonte_operacional"),
        "fonte_transferencia": operacao.get("fonte_transferencia"),
        "convergencia_operacional": operacao.get("convergencia_operacional"),
        "evidencias_operacionais": operacao.get("evidencias_operacionais"),
        "auto_aplicar_operacional": bool(operacao.get("auto_aplicar_operacional")),
        **meta,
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

