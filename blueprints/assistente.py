from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from flask import Blueprint, jsonify, render_template, request, Response, stream_with_context
from flask_login import current_user, login_required

from database import get_db_connection, _ensure_user_config
from common import _visao_where
from services import _centavos_to_reais, _add_months
from services_v21_additions import burn_rate_info

# BUGFIX: Adicionada a importação do gerar_stream_gemini que estava a faltar
from ai_services import (build_ai_snapshot, gerar_resposta_assistente,
                          gerar_stream_openai, gerar_stream_claude, gerar_stream_gemini)


bp = Blueprint("assistente", __name__)


@bp.route("/assistente", methods=["GET"])
@login_required
def assistente():
    """Tela do assistente (chat + simulador 'cabe no bolso?')."""
    uid = int(current_user.id)
    mes = (request.args.get("mes") or datetime.now().strftime("%Y-%m")).strip()
    q = (request.args.get("q") or "").strip()

    with get_db_connection() as conn:
        cfg = _ensure_user_config(conn, uid)
        try:
            _, _, modo_casa, casa_id = _visao_where(conn, uid)
            snapshot = build_ai_snapshot(conn, uid, mes, cfg, casa_id if modo_casa else None)
        except Exception:
            snapshot = {"mes": mes, "kpis": {}, "saude_financeira": {}}

    return render_template("assistente.html", mes=mes, q=q, cfg=cfg, snapshot=snapshot)


@bp.route("/api/assistente", methods=["POST"])
@login_required
def api_assistente():
    uid = int(current_user.id)

    data = request.get_json(silent=True) or {}
    pergunta = (data.get("mensagem") or "").strip()
    mes = (data.get("mes") or datetime.now().strftime("%Y-%m")).strip()
    historico = data.get("historico") or []
    
    if not isinstance(historico, list):
        historico = []

    if not pergunta:
        return jsonify({"error": "Mensagem vazia."}), 400

    with get_db_connection() as conn:
        where_visao, params_visao, modo_casa, casa_id = _visao_where(conn, uid)
        cfg = _ensure_user_config(conn, uid)
        snapshot = build_ai_snapshot(conn, uid, mes, cfg, casa_id if modo_casa else None)
        
        resultado = gerar_resposta_assistente(pergunta, snapshot, cfg, conn=conn, uid=uid,
                                              historico=historico)

    resposta = resultado["resposta"]
    _is_rate_limit = any(x in (resposta or "") for x in ["Limite", "limite", "429", "Too Many", "quota"])
    if _is_rate_limit and resultado.get("acao_executada") is False:
        return jsonify({
            "error": resposta,
            "rate_limited": True,
        }), 429

    return jsonify({
        "answer": resposta,
        "acao_executada": resultado.get("acao_executada", False),
    })


@bp.route("/api/assistente/stream", methods=["POST"])
@login_required
def api_assistente_stream():
    """Endpoint SSE para streaming de resposta — efeito digitando."""
    import os as _os
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    pergunta = (data.get("mensagem") or "").strip()
    mes = (data.get("mes") or datetime.now().strftime("%Y-%m")).strip()
    historico = data.get("historico") or []

    if not pergunta:
        return jsonify({"error": "Mensagem vazia."}), 400

    with get_db_connection() as conn:
        where_visao, params_visao, modo_casa, casa_id = _visao_where(conn, uid)
        cfg = _ensure_user_config(conn, uid)
        snapshot = build_ai_snapshot(conn, uid, mes, cfg, casa_id if modo_casa else None)

    provider = (cfg.get("ai_provider") or "off").strip().lower()
    model    = (cfg.get("ai_model") or "").strip()

    def _generate():
        try:
            if provider == "openai":
                key = _os.getenv("OPENAI_API_KEY", "").strip()
                if key:
                    for chunk in gerar_stream_openai(pergunta, snapshot, key, model, historico):
                        yield f"data: {json.dumps({'chunk': chunk})}\n\n"
                    yield "data: [DONE]\n\n"
                    return
                else:
                    yield f"data: {json.dumps({'chunk': '⚠️ Chave de API da OpenAI não está configurada no servidor.'})}\n\n"
                    
            elif provider == "anthropic":
                key = _os.getenv("ANTHROPIC_API_KEY", "").strip()
                if key:
                    for chunk in gerar_stream_claude(pergunta, snapshot, key, model, historico):
                        yield f"data: {json.dumps({'chunk': chunk})}\n\n"
                    yield "data: [DONE]\n\n"
                    return
                else:
                    yield f"data: {json.dumps({'chunk': '⚠️ Chave de API da Anthropic não está configurada no servidor.'})}\n\n"
            
            # BUGFIX: Integração com o Gemini que faltava!
            elif provider == "gemini":
                key = _os.getenv("GEMINI_API_KEY", "").strip()
                if key:
                    for chunk in gerar_stream_gemini(pergunta, snapshot, key, model, historico):
                        yield f"data: {json.dumps({'chunk': chunk})}\n\n"
                    yield "data: [DONE]\n\n"
                    return
                else:
                    yield f"data: {json.dumps({'chunk': '⚠️ Chave de API do Google Gemini não está configurada no servidor.'})}\n\n"

        except Exception as e:
        erro_msg = f"\n\n[Erro de IA: {str(e)}]"
        yield "data: " + json.dumps({"chunk": erro_msg}) + "\n\n"
            yield "data: [DONE]\n\n"
            return

        # Fallback local
        from ai_services import _resposta_local
        resposta = _resposta_local(pergunta, snapshot)
        yield f"data: {json.dumps({'chunk': resposta})}\n\n"
        yield "data: [DONE]\n\n"

    return Response(stream_with_context(_generate()),
                    mimetype="text/event-stream",
                    headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@bp.route("/api/cabe_no_bolso", methods=["POST"])
@login_required
def api_cabe_no_bolso():
    """Verificação determinística (e rápida) do tipo 'isso cabe no meu bolso?'."""
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}

    try:
        valor = float(data.get("valor") or 0.0)
    except Exception:
        valor = 0.0
    try:
        parcelas = int(data.get("parcelas") or 1)
    except Exception:
        parcelas = 1

    mes = (data.get("mes") or datetime.now().strftime("%Y-%m")).strip()

    if valor <= 0:
        return jsonify({"error": "Valor inválido."}), 400
        
    parcelas = max(1, min(parcelas, 360))
    impacto_mes = round(valor / parcelas, 2)

    with get_db_connection() as conn:
        where_visao, params_visao, modo_casa, casa_id = _visao_where(conn, uid)
        cfg = _ensure_user_config(conn, uid)

        contas = conn.execute("SELECT COALESCE(saldo_atual,0) AS s FROM contas WHERE usuario_id = ?", (uid,)).fetchall()
        saldo_total_contas = sum(_centavos_to_reais(r["s"], 0.0) for r in contas)

        recorrentes_pend = conn.execute(
            "SELECT COALESCE(SUM(r.valor), 0) AS total FROM recorrentes r "
            "WHERE r.usuario_id = ? AND COALESCE(r.ativo, 1) = 1 "
            "AND NOT EXISTS (SELECT 1 FROM recorrentes_execucoes e WHERE e.recorrente_id = r.id AND e.ano_mes = ? AND e.usuario_id = ?)",
            (uid, mes, uid),
        ).fetchone()["total"]
        
        saldo_projetado = saldo_total_contas + _centavos_to_reais(recorrentes_pend, 0.0)

        br = burn_rate_info(conn, uid, mes, casa_id if modo_casa else None)
        restante_orc = 0.0
        for c in br.get("categorias", []):
            try:
                restante_orc += max(0, (int(c.get("orc_centavos") or 0) - int(c.get("real_centavos") or 0))) / 100.0
            except Exception:
                pass
        restante_orc = round(restante_orc, 2)

        # FIX UX-006: Utilização do helper de datas limpo
        hoje = date.today()
        m1 = (hoje.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        m2 = _add_months(m1 + "-01", -1)[:7]
        m3 = _add_months(m1 + "-01", -2)[:7]

        date_expr = "COALESCE(data_pagamento, data_competencia)"

        rows = conn.execute(
            f"SELECT strftime('%Y-%m', {date_expr}) AS ym, COALESCE(SUM(valor),0) AS total "
            f"FROM lancamentos WHERE {where_visao} AND valor < 0 AND COALESCE(realizado,'SIM') = 'SIM' "
            f"AND strftime('%Y-%m', {date_expr}) IN (?, ?, ?) GROUP BY ym",
            (*params_visao, m1, m2, m3),
        ).fetchall()
        
        media = sum(abs(_centavos_to_reais(r["total"], 0.0)) for r in rows) / 3.0 if rows else 0.0
        reserva_alvo = round(media * int(cfg.get("reserva_meses", 6)), 2)
        reserva_atual = _centavos_to_reais(
            conn.execute(
                "SELECT COALESCE(SUM(COALESCE(acumulado,0)),0) AS total FROM patrimonio "
                "WHERE usuario_id = ? AND (lower(tipo) IN ('reserva','projeto') OR lower(descricao) LIKE '%reserva%')",
                (uid,),
            ).fetchone()["total"],
            0.0,
        )
        gap = round(max(0.0, reserva_alvo - reserva_atual), 2)

    # Regras e Lógica
    saldo_depois = round(saldo_projetado - impacto_mes, 2)
    ok = (saldo_depois >= 0) and (impacto_mes <= max(0.0, restante_orc))

    if parcelas > 1:
        titulo = f"{'Cabe' if ok else 'Atenção'} — {parcelas}x de {_fmt_brl(impacto_mes)}"
        detalhe_parc = f"Impacto estimado no mês: {_fmt_brl(impacto_mes)} (por {parcelas} meses)."
    else:
        titulo = f"{'Cabe' if ok else 'Atenção'} — {_fmt_brl(valor)} à vista"
        detalhe_parc = f"Impacto estimado no mês: {_fmt_brl(valor)}."

    pontos = []
    pontos.append(f"Saldo projetado após a compra: <b>{_fmt_brl(saldo_depois)}</b>")
    pontos.append(f"Orçamento restante (categorias com meta): <b>{_fmt_brl(restante_orc)}</b>")
    
    # 🚀 NOVIDADE: Alerta de Risco de Comprometimento para grandes compras
    if reserva_atual > 0:
        pct_reserva = (valor / reserva_atual) * 100
        if pct_reserva >= 20:
            pontos.append(f"⚠️ <b>Risco:</b> Esta compra equivale a <b>{pct_reserva:.1f}%</b> da sua reserva de emergência inteira.")
            
    if gap > 0:
        pontos.append(f"Você ainda está <b>{_fmt_brl(gap)}</b> abaixo da sua reserva-alvo.")

    resumo = detalhe_parc + "<br>" + " • " + "<br> • ".join(pontos)

    return jsonify({
        "ok": bool(ok),
        "titulo": titulo,
        "resumo": resumo,
        "debug": {
            "saldo_projetado": saldo_projetado,
            "saldo_depois": saldo_depois,
            "restante_orc": restante_orc,
            "reserva_gap": gap,
        }
    })


def _fmt_brl(v: float) -> str:
    try:
        s = f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
        return f"R$ {s}"
    except Exception:
        return f"R$ {v}"