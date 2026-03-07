from __future__ import annotations

import json
from datetime import datetime

from flask import Blueprint, jsonify, render_template, request
from flask_login import current_user, login_required

from database import get_db_connection, _ensure_user_config
from common import _visao_where
from ai_services import build_ai_snapshot, gerar_resposta_assistente

bp = Blueprint("assistente", __name__)

def _fmt_brl(valor_cents: int | float) -> str:
    """Formata centavos para R$ X.XXX,XX"""
    v = abs(float(valor_cents) / 100)
    s = f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    sinal = "- " if valor_cents < 0 else ""
    return f"{sinal}R$ {s}"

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
            snapshot = {"mes": mes, "kpis": {}}

    return render_template("assistente.html", mes=mes, q=q, snapshot=snapshot)


@bp.route("/api/assistente", methods=["POST"])
@login_required
def api_assistente():
    """API Síncrona JSON - Comunica com o Oráculo"""
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    mensagem = str(data.get("mensagem", "")).strip()
    mes = str(data.get("mes", "")).strip()
    historico = data.get("historico", [])

    if not mensagem:
        return jsonify({"error": "Mensagem vazia."}), 400

    with get_db_connection() as conn:
        cfg = _ensure_user_config(conn, uid)
        if not cfg.get("ai_habilitada"):
            return jsonify({"error": "O Motor de Inteligência Artificial está desativado nas Configurações."}), 403

        _, _, modo_casa, casa_id = _visao_where(conn, uid)
        snapshot = build_ai_snapshot(conn, uid, mes, cfg, casa_id if modo_casa else None)

        try:
            # FIX: Extrai apenas a string da resposta para evitar o bug [object Object]
            resposta_dict = gerar_resposta_assistente(
                mensagem, snapshot, cfg,
                conn=conn, uid=uid, historico=historico
            )
            texto_final = resposta_dict.get("resposta", "A IA não conseguiu gerar uma resposta.")
            return jsonify({"resposta": texto_final})
        except Exception as e:
            import logging
            logging.getLogger(__name__).error(f"[IA Erro]: {e}")
            return jsonify({"error": f"Falha no Oráculo de IA. Verifique as configurações."}), 500


@bp.route("/api/cabe-no-bolso", methods=["POST"])
@login_required
def api_cabe_no_bolso():
    """Calculadora preditiva avançada de risco financeiro"""
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    valor = float(data.get("valor", 0.0))
    parcelas = int(data.get("parcelas", 1))
    mes = str(data.get("mes", datetime.now().strftime("%Y-%m"))).strip()

    if valor <= 0:
        return jsonify({"error": "Valor inválido."}), 400

    with get_db_connection() as conn:
        cfg = _ensure_user_config(conn, uid)
        _, _, modo_casa, casa_id = _visao_where(conn, uid)
        snapshot = build_ai_snapshot(conn, uid, mes, cfg, casa_id if modo_casa else None)

    # Extração de Dados (FIX: Usa as chaves novas do build_ai_snapshot)
    kpis = snapshot.get("kpis", {})
    saldo_atual = kpis.get("saldo_mes", 0)
    disponivel = kpis.get("disponivel", 0)
    reserva_gap = kpis.get("reserva_gap", 0)
    reserva_atual = kpis.get("reserva_atual", 0)
    
    meta_desp = kpis.get("orcamento_total_despesas", 0)
    real_desp = kpis.get("orcamento_realizado_despesas", 0)
    restante_orc = meta_desp - real_desp if meta_desp > 0 else 0

    # Matemática
    valor_cents = int(valor * 100)
    impacto_mes = valor_cents // parcelas if parcelas > 1 else valor_cents

    ok = True
    if meta_desp > 0 and impacto_mes > restante_orc:
        ok = False
    if impacto_mes > disponivel:
        ok = False

    saldo_depois = saldo_atual - impacto_mes

    if parcelas > 1:
        titulo = f"{'Aprovado' if ok else 'Atenção'} — {parcelas}x de {_fmt_brl(impacto_mes)}"
        detalhe_parc = f"Impacto mensal na conta: {_fmt_brl(impacto_mes)} (durante {parcelas} meses)."
    else:
        titulo = f"{'Cabe no bolso' if ok else 'Atenção'} — {_fmt_brl(valor_cents)} à vista"
        detalhe_parc = f"Impacto direto neste mês: {_fmt_brl(valor_cents)}."

    pontos = [f"Saldo do mês projetado após a compra: <b>{_fmt_brl(saldo_depois)}</b>"]
    if meta_desp > 0:
        pontos.append(f"Orçamento livre restante: <b>{_fmt_brl(restante_orc)}</b>")
        
    if reserva_atual > 0:
        pct_reserva = (valor_cents / reserva_atual) * 100
        if pct_reserva >= 20:
            pontos.append(f"⚠️ <b>Perigo:</b> Esta compra custa o equivalente a <b>{pct_reserva:.1f}%</b> da sua reserva de emergência!")
            
    if reserva_gap > 0:
        pontos.append(f"Faltam-lhe <b>{_fmt_brl(reserva_gap)}</b> para atingir a sua margem de segurança.")

    resumo = detalhe_parc + "<br><br> • " + "<br> • ".join(pontos)

    return jsonify({
        "ok": bool(ok),
        "titulo": titulo,
        "resumo": resumo
    })