from __future__ import annotations


import json
import logging
import sqlite3
_log = logging.getLogger(__name__)
from datetime import datetime

from flask import Blueprint, jsonify, render_template, request, redirect, url_for
from flask_login import current_user, login_required

from database import get_db_connection, _ensure_user_config, ensure_defensive_schema_compatibility
from common import _visao_where
from ai_services import build_ai_snapshot, gerar_resposta_assistente
from implantacao_snapshots import table_cols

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
    wants_pwa = str(request.args.get("pwa") or "").strip().lower() in {"1", "true", "yes", "sim"}

    if wants_pwa:
        params = {"aba": "assistente", "modo": "perguntar"}
        if q:
            params["texto"] = q
        return redirect(url_for("lancamentos.lancar_rapido", **params))

    with get_db_connection() as conn:
        ensure_defensive_schema_compatibility(conn)
        cfg = _ensure_user_config(conn, uid)
        try:
            _, _, modo_casa, casa_id = _visao_where(conn, uid)
            snapshot = build_ai_snapshot(conn, uid, mes, cfg, casa_id if modo_casa else None)
        except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError):
            _log.warning('[assistente] snapshot falhou')
            snapshot = {"mes": mes, "kpis": {}}

        try:
            cartoes_cols = table_cols(conn, 'cartoes', contexto='assistente:cartoes_sim')
            where_ativo = " AND COALESCE(ativo, 1) = 1" if "ativo" in cartoes_cols else ""
            cartoes_rows = conn.execute(
                f"""SELECT nome, dia_fechamento, dia_vencimento
                   FROM   cartoes
                   WHERE  usuario_id = ?{where_ativo}
                   ORDER  BY nome""",
                (uid,),
            ).fetchall()
            cartoes_sim = [dict(c) for c in cartoes_rows]
        except Exception as _e:
            _log.warning("[assistente] cartoes_sim falhou: %s", _e)
            cartoes_sim = []

    return render_template("assistente.html", mes=mes, q=q, snapshot=snapshot, cartoes_sim=cartoes_sim)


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
        ensure_defensive_schema_compatibility(conn)
        cfg = _ensure_user_config(conn, uid)
        if not cfg.get("ai_habilitada"):
            return jsonify({"error": "O Motor de Inteligência Artificial está desativado nas Configurações."}), 403

        _, _, modo_casa, casa_id = _visao_where(conn, uid)
        snapshot = build_ai_snapshot(conn, uid, mes, cfg, casa_id if modo_casa else None)

        try:
            resposta_dict = gerar_resposta_assistente(
                mensagem, snapshot, cfg,
                conn=conn, uid=uid, historico=historico
            )
            texto_final = resposta_dict.get("resposta", "A IA não conseguiu gerar uma resposta.")
            return jsonify({
                "resposta": texto_final,
                "acao_executada": bool(resposta_dict.get("acao_executada")),
                "resultado_acao": resposta_dict.get("resultado_acao"),
            })
        except Exception as e:
            logging.getLogger(__name__).error("[IA Erro]: %s", e)
            return jsonify({"error": f"Falha no Oráculo de IA. Verifique as configurações."}), 500


@bp.route("/api/cabe-no-bolso", methods=["POST"])
@login_required
def api_cabe_no_bolso():
    """Calculadora preditiva: impacto + comparativo à vista vs parcelado"""
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}

    try:
        valor = float(str(data.get("valor", 0)).replace(",", "."))
    except (ValueError, TypeError):
        _log.warning('[assistente] Erro silencioso em: valor = float(str(data.get(valor, 0)).replace(,, .')
        valor = 0.0

    try:
        parcelas = max(1, int(data.get("parcelas", 1)))
    except (ValueError, TypeError):
        _log.warning('[assistente] Erro silencioso em: parcelas = max(1, int(data.get(parcelas, 1)))')
        parcelas = 1

    try:
        juros_mes = float(str(data.get("juros_mes", 0)).replace(",", "."))
    except (ValueError, TypeError):
        _log.warning('[assistente] Erro silencioso em: juros_mes = float(str(data.get(juros_mes, 0)).repl')
        juros_mes = 0.0

    mes = str(data.get("mes", datetime.now().strftime("%Y-%m"))).strip()

    if valor <= 0:
        return jsonify({"error": "Insira um valor maior que zero."}), 400

    with get_db_connection() as conn:
        ensure_defensive_schema_compatibility(conn)
        cfg = _ensure_user_config(conn, uid)
        _, _, modo_casa, casa_id = _visao_where(conn, uid)
        snapshot = build_ai_snapshot(conn, uid, mes, cfg, casa_id if modo_casa else None)

    kpis = snapshot.get("kpis", {})

    # Todos os valores do snapshot já estão em REAIS (float)
    saldo_mes      = float(kpis.get("saldo_mes", 0) or 0)
    disponivel     = float(kpis.get("disponivel", 0) or 0)
    reserva_gap    = float(kpis.get("reserva_gap", 0) or 0)
    reserva_atual  = float(kpis.get("reserva_atual", 0) or 0)
    receitas_mes   = float(kpis.get("receitas_mes", 0) or 0)
    meta_desp      = float(kpis.get("orcamento_total_despesas", 0) or 0)
    real_desp      = float(kpis.get("orcamento_realizado_despesas", 0) or 0)
    restante_orc   = (meta_desp - real_desp) if meta_desp > 0 else 0.0

    def _brl(v): return _fmt_brl(int(round(v * 100)))

    # ── À VISTA ──────────────────────────────────────────────────────
    impacto_avista = valor
    saldo_pos_avista = saldo_mes - impacto_avista
    ok_avista = True
    alertas_avista = []

    if impacto_avista > disponivel:
        ok_avista = False
        alertas_avista.append(f"Saldo disponível insuficiente ({_brl(disponivel)})")
    if meta_desp > 0 and impacto_avista > restante_orc:
        ok_avista = False
        alertas_avista.append(f"Estoura o orçamento mensal (sobra {_brl(max(0, restante_orc))})")
    if reserva_atual > 0 and (impacto_avista / reserva_atual) >= 0.20:
        alertas_avista.append(f"Compromete {(impacto_avista/reserva_atual)*100:.0f}% da reserva de emergência")

    # ── PARCELADO ────────────────────────────────────────────────────
    # Calcula total com juros compostos (Price), ou sem juros se juros_mes=0
    if parcelas > 1 and juros_mes > 0:
        i = juros_mes / 100.0
        # Fórmula Price: PMT = PV * i*(1+i)^n / ((1+i)^n - 1)
        fator = (1 + i) ** parcelas
        parcela_valor = valor * i * fator / (fator - 1)
        total_parcelado = parcela_valor * parcelas
        total_juros = total_parcelado - valor
    else:
        parcela_valor = valor / parcelas if parcelas > 1 else valor
        total_parcelado = valor
        total_juros = 0.0

    impacto_parc_mes = parcela_valor  # custo mensal
    saldo_pos_parc = saldo_mes - impacto_parc_mes
    ok_parc = True
    alertas_parc = []

    if impacto_parc_mes > disponivel:
        ok_parc = False
        alertas_parc.append(f"Parcela maior que o saldo disponível ({_brl(disponivel)})")
    if meta_desp > 0 and impacto_parc_mes > restante_orc:
        ok_parc = False
        alertas_parc.append(f"Parcela estoura o orçamento mensal (sobra {_brl(max(0, restante_orc))})")

    # ── RECOMENDAÇÃO ─────────────────────────────────────────────────
    if parcelas == 1:
        recomendacao = "avista"
        motivo_rec = "Sem parcelamento selecionado — pagamento único."
    elif not ok_avista and ok_parc:
        recomendacao = "parcelar"
        motivo_rec = f"À vista comprometeria o orçamento; parcelar em {parcelas}x de {_brl(parcela_valor)} é viável."
    elif ok_avista and not ok_parc:
        recomendacao = "avista"
        motivo_rec = "Você tem saldo para pagar à vista e evita o custo de juros."
    elif not ok_avista and not ok_parc:
        recomendacao = "nenhum"
        motivo_rec = "Nenhuma das opções cabe no orçamento atual. Considere adiar a compra."
    elif total_juros > 0:
        # Ambos viáveis mas há juros: pagar à vista economiza
        recomendacao = "avista"
        motivo_rec = f"Parcelando você pagará {_brl(total_juros)} a mais em juros. Vale pagar à vista."
    else:
        # Sem juros, ambos viáveis: parcelar preserva fluxo de caixa
        if receitas_mes > 0 and (impacto_avista / receitas_mes) > 0.30:
            recomendacao = "parcelar"
            motivo_rec = f"Sem juros e o pagamento à vista consumiria {(impacto_avista/receitas_mes)*100:.0f}% da sua renda mensal. Parcelar preserva o caixa."
        else:
            recomendacao = "avista"
            motivo_rec = "Sem juros no parcelamento, mas pagar à vista encerra a dívida imediatamente."

    return jsonify({
        "ok": ok_avista or ok_parc,
        "recomendacao": recomendacao,
        "motivo_rec": motivo_rec,
        "avista": {
            "ok": ok_avista,
            "valor": _brl(valor),
            "saldo_depois": _brl(saldo_pos_avista),
            "alertas": alertas_avista,
        },
        "parcelado": {
            "ok": ok_parc,
            "parcelas": parcelas,
            "parcela_valor": _brl(parcela_valor),
            "total": _brl(total_parcelado),
            "total_juros": _brl(total_juros),
            "tem_juros": total_juros > 0,
            "saldo_depois": _brl(saldo_pos_parc),
            "alertas": alertas_parc,
        },
        "contexto": {
            "disponivel": _brl(disponivel),
            "saldo_mes": _brl(saldo_mes),
            "restante_orc": _brl(restante_orc) if meta_desp > 0 else None,
            "reserva_gap": _brl(reserva_gap) if reserva_gap > 0 else None,
        }
    })