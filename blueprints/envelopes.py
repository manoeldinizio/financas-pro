"""
blueprints/envelopes.py — Orçamento por Envelopes / Carteiras Virtuais (v25 Turbinado)
Inspirado no YNAB: separe dinheiro em "envelopes" com finalidades específicas.
Útil para: obra de construção, viagem, reforma, projetos paralelos.
"""
from __future__ import annotations

import logging
_log = logging.getLogger(__name__)

from datetime import datetime, date

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection
from services import _parse_centavos, _centavos_to_reais, _safe_ymd, _norm_text
from settings import APP_VERSION

bp = Blueprint("envelopes", __name__)

CORES_PADRAO = [
    "#FF385C", "#00A699", "#FC642D", "#6B4EFF",
    "#2196F3", "#4CAF50", "#FF9800", "#9C27B0",
    "#E91E63", "#00BCD4", "#8BC34A", "#FF5722",
]

ICONES_PADRAO = [
    "🏠", "🚗", "✈️", "🎓", "🏗️", "💊", "🛒",
    "🎮", "📱", "🎁", "💼", "🌱", "🐾", "🍕",
]


# ─────────────────────────────────────────────────────────────────────────────
# Painel principal
# ─────────────────────────────────────────────────────────────────────────────
@bp.route("/envelopes", methods=["GET"])
@login_required
def envelopes():
    uid = int(current_user.id)

    with get_db_connection() as conn:
        envs_raw = [dict(r) for r in conn.execute(
            "SELECT * FROM envelopes WHERE usuario_id=? AND COALESCE(ativo,1)=1 ORDER BY nome",
            (uid,)
        ).fetchall()]

        envelopes_data = []
        for env in envs_raw:
            env["valor_meta"] = _centavos_to_reais(env.get("valor_meta"), 0.0)

            # Total alocado neste envelope
            total_alocado = conn.execute(
                "SELECT COALESCE(SUM(valor),0) AS t FROM envelope_alocacoes WHERE envelope_id=? AND usuario_id=?",
                (env["id"], uid)
            ).fetchone()["t"]
            env["total_alocado"] = _centavos_to_reais(total_alocado, 0.0)

            # Saldo disponível
            env["saldo_disponivel"] = round(env["valor_meta"] - env["total_alocado"], 2)

            # Percentual gasto
            if env["valor_meta"] > 0:
                env["pct_gasto"] = min(100.0, round(env["total_alocado"] / env["valor_meta"] * 100, 1))
            else:
                env["pct_gasto"] = 0.0

            # Últimas alocações
            alocacoes = [dict(r) for r in conn.execute(
                """SELECT ea.*, l.descricao AS lanc_desc
                   FROM envelope_alocacoes ea
                   LEFT JOIN lancamentos l ON l.id = ea.lancamento_id
                   WHERE ea.envelope_id=? AND ea.usuario_id=?
                   ORDER BY ea.data DESC LIMIT 5""",
                (env["id"], uid)
            ).fetchall()]
            for a in alocacoes:
                a["valor"] = _centavos_to_reais(a.get("valor"), 0.0)
            env["alocacoes_recentes"] = alocacoes

            envelopes_data.append(env)

        # Resumo geral
        total_meta = sum(e["valor_meta"] for e in envelopes_data)
        total_alocado_geral = sum(e["total_alocado"] for e in envelopes_data)
        total_saldo = total_meta - total_alocado_geral

        # Contas do usuário para poder alocar (Informativo no modal)
        contas = [dict(c) for c in conn.execute(
            "SELECT id, nome, saldo_atual FROM contas WHERE usuario_id=?", (uid,)
        ).fetchall()]
        for c in contas:
            c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)

        # Lançamentos sem envelope associado (para vincular)
        lancamentos_livres = [dict(r) for r in conn.execute(
            """SELECT l.id, l.descricao, l.data_competencia, l.valor
               FROM lancamentos l
               WHERE l.usuario_id=?
               AND l.valor < 0
               AND NOT EXISTS (
                   SELECT 1 FROM envelope_alocacoes ea WHERE ea.lancamento_id = l.id
               )
               ORDER BY l.data_competencia DESC LIMIT 50""",
            (uid,)
        ).fetchall()]
        
        # NOVIDADE: Mapeamento de Sugestão de Envelope para Lançamentos Órfãos
        nomes_envelopes = {e["id"]: _norm_text(e["nome"]) for e in envelopes_data}
        
        for l in lancamentos_livres:
            l["valor"] = abs(_centavos_to_reais(l.get("valor"), 0.0))
            l["sugestao_envelope_id"] = None
            
            desc_norm = _norm_text(l.get("descricao") or "")
            for env_id, env_nome in nomes_envelopes.items():
                if len(env_nome) > 3 and (env_nome in desc_norm):
                    l["sugestao_envelope_id"] = env_id
                    break

        return render_template(
            "envelopes.html",
            envelopes=envelopes_data,
            total_meta=total_meta,
            total_alocado=total_alocado_geral,
            total_saldo=total_saldo,
            contas=contas,
            lancamentos_livres=lancamentos_livres,
            cores=CORES_PADRAO,
            icones=ICONES_PADRAO,
            app_version=APP_VERSION,
        )


# ─────────────────────────────────────────────────────────────────────────────
# CRUD Envelopes
# ─────────────────────────────────────────────────────────────────────────────
@bp.route("/envelopes/criar", methods=["POST"])
@login_required
def criar_envelope():
    uid = int(current_user.id)
    nome = (request.form.get("nome") or "").strip()
    descricao = (request.form.get("descricao") or "").strip() or None
    valor_meta = abs(_parse_centavos(request.form.get("valor_meta") or "0"))
    cor = request.form.get("cor") or "#FF385C"
    icone = request.form.get("icone") or "📦"

    if not nome:
        flash("Nome do envelope é obrigatório.", "warning")
        return redirect(url_for("envelopes.envelopes"))

    with get_db_connection() as conn:
        conn.execute(
            """INSERT INTO envelopes (nome, descricao, valor_meta, cor, icone, usuario_id)
               VALUES (?,?,?,?,?,?)""",
            (nome, descricao, valor_meta, cor, icone, uid)
        )
        conn.commit()
    flash(f"Envelope '{nome}' criado com sucesso!", "success")
    return redirect(url_for("envelopes.envelopes"))


@bp.route("/envelopes/editar/<int:env_id>", methods=["POST"])
@login_required
def editar_envelope(env_id: int):
    uid = int(current_user.id)
    nome = (request.form.get("nome") or "").strip()
    descricao = (request.form.get("descricao") or "").strip() or None
    valor_meta = abs(_parse_centavos(request.form.get("valor_meta") or "0"))
    cor = request.form.get("cor") or "#FF385C"
    icone = request.form.get("icone") or "📦"

    if not nome:
        flash("Nome é obrigatório.", "warning")
        return redirect(url_for("envelopes.envelopes"))

    with get_db_connection() as conn:
        conn.execute(
            """UPDATE envelopes SET nome=?, descricao=?, valor_meta=?, cor=?, icone=?
               WHERE id=? AND usuario_id=?""",
            (nome, descricao, valor_meta, cor, icone, env_id, uid)
        )
        conn.commit()
    flash(f"Envelope '{nome}' atualizado.", "success")
    return redirect(url_for("envelopes.envelopes"))


@bp.route("/envelopes/arquivar/<int:env_id>", methods=["POST"])
@login_required
def arquivar_envelope(env_id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        conn.execute(
            "UPDATE envelopes SET ativo=0 WHERE id=? AND usuario_id=?",
            (env_id, uid)
        )
        conn.commit()
    flash("Envelope arquivado. Ele deixará de aparecer no painel principal.", "info")
    return redirect(url_for("envelopes.envelopes"))


# ─────────────────────────────────────────────────────────────────────────────
# Alocações
# ─────────────────────────────────────────────────────────────────────────────
@bp.route("/envelopes/alocar", methods=["POST"])
@login_required
def alocar():
    """Adiciona um valor a um envelope (pode vincular um lançamento existente)."""
    uid = int(current_user.id)
    env_id = request.form.get("envelope_id")
    valor = abs(_parse_centavos(request.form.get("valor") or "0"))
    descricao = (request.form.get("descricao") or "").strip() or None
    data = _safe_ymd(request.form.get("data") or date.today().isoformat())
    lancamento_id = request.form.get("lancamento_id") or None

    if not env_id:
        flash("Selecione um envelope.", "warning")
        return redirect(url_for("envelopes.envelopes"))

    with get_db_connection() as conn:
        env = conn.execute(
            "SELECT id, nome FROM envelopes WHERE id=? AND usuario_id=?",
            (int(env_id), uid)
        ).fetchone()
        if not env:
            flash("Envelope não encontrado.", "danger")
            return redirect(url_for("envelopes.envelopes"))

        # BUGFIX BOLA: Validação para impedir manipulação de IDs
        if lancamento_id:
            lanc = conn.execute("SELECT id FROM lancamentos WHERE id=? AND usuario_id=?", (int(lancamento_id), uid)).fetchone()
            if not lanc:
                flash("Tentativa inválida de vincular um lançamento que não lhe pertence.", "danger")
                return redirect(url_for("envelopes.envelopes"))

        conn.execute(
            """INSERT INTO envelope_alocacoes (envelope_id, lancamento_id, descricao, valor, data, usuario_id)
               VALUES (?,?,?,?,?,?)""",
            (int(env_id),
             int(lancamento_id) if lancamento_id else None,
             descricao,
             valor,
             data, uid)
        )
        conn.commit()
        
    if not lancamento_id:
        flash(f"Valor alocado em '{env['nome']}'. Aviso: Alocações avulsas não deduzem dinheiro das contas bancárias.", "info")
    else:
        flash(f"Lançamento vinculado ao envelope '{env['nome']}'.", "success")
        
    return redirect(url_for("envelopes.envelopes"))


@bp.route("/envelopes/alocacoes/remover/<int:aloc_id>", methods=["POST"])
@login_required
def remover_alocacao(aloc_id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        conn.execute(
            "DELETE FROM envelope_alocacoes WHERE id=? AND usuario_id=?",
            (aloc_id, uid)
        )
        conn.commit()
    flash("Alocação removida com sucesso. O saldo retornou ao envelope.", "success")
    return redirect(url_for("envelopes.envelopes"))


# ─────────────────────────────────────────────────────────────────────────────
# API: dados de um envelope específico
# ─────────────────────────────────────────────────────────────────────────────
@bp.route("/api/envelopes/<int:env_id>")
@login_required
def api_envelope(env_id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        env = conn.execute(
            "SELECT * FROM envelopes WHERE id=? AND usuario_id=?",
            (env_id, uid)
        ).fetchone()
        if not env:
            return jsonify({"error": "not found"}), 404

        total_alocado = conn.execute(
            "SELECT COALESCE(SUM(valor),0) AS t FROM envelope_alocacoes WHERE envelope_id=? AND usuario_id=?",
            (env_id, uid)
        ).fetchone()["t"]

        alocacoes = [dict(r) for r in conn.execute(
            """SELECT ea.*, l.descricao AS lanc_desc
               FROM envelope_alocacoes ea
               LEFT JOIN lancamentos l ON l.id = ea.lancamento_id
               WHERE ea.envelope_id=? AND ea.usuario_id=?
               ORDER BY ea.data DESC""",
            (env_id, uid)
        ).fetchall()]
        for a in alocacoes:
            a["valor"] = _centavos_to_reais(a.get("valor"), 0.0)

        meta = _centavos_to_reais(env["valor_meta"], 0.0)
        alocado = _centavos_to_reais(total_alocado, 0.0)

        return jsonify({
            "id": env["id"],
            "nome": env["nome"],
            "descricao": env["descricao"],
            "cor": env["cor"],
            "icone": env["icone"],
            "valor_meta": meta,
            "total_alocado": alocado,
            "saldo_disponivel": round(meta - alocado, 2),
            "pct_gasto": min(100.0, round(alocado / meta * 100, 1)) if meta > 0 else 0.0,
            "alocacoes": alocacoes,
        })


@bp.route("/api/envelopes/resumo")
@login_required
def api_resumo_envelopes():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        envs = conn.execute(
            "SELECT id, nome, cor, icone, valor_meta FROM envelopes WHERE usuario_id=? AND COALESCE(ativo,1)=1",
            (uid,)
        ).fetchall()
        result = []
        for env in envs:
            total = conn.execute(
                "SELECT COALESCE(SUM(valor),0) AS t FROM envelope_alocacoes WHERE envelope_id=? AND usuario_id=?",
                (env["id"], uid)
            ).fetchone()["t"]
            meta = abs(_centavos_to_reais(env["valor_meta"], 0.0))
            alocado = _centavos_to_reais(total, 0.0)
            result.append({
                "id": env["id"],
                "nome": env["nome"],
                "cor": env["cor"],
                "icone": env["icone"],
                "meta": meta,
                "alocado": alocado,
                "pct": min(100.0, round(alocado / max(meta, 1) * 100, 1)) if meta > 0 else 0.0,
            })
        return jsonify(result)