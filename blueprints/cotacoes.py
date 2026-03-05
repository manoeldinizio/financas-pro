"""Blueprint de Cotações de Ativos (Fase 2 — Sincronização de Investimentos).

Endpoints:
  GET  /api/cotacoes/<ticker>                       – cotação em tempo real
  POST /api/patrimonio/<id>/atualizar_cotacao       – salva cotação no patrimônio
  POST /api/cotacoes/batch                          – múltiplos tickers
"""
from __future__ import annotations

import logging
from datetime import datetime

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from database import get_db_connection
from services_v21_additions import buscar_cotacao_ativo

bp = Blueprint("cotacoes", __name__)
log = logging.getLogger(__name__)


def _get_brapi_token() -> str:
    try:
        from settings import BRAPI_TOKEN
        return BRAPI_TOKEN or ""
    except ImportError:
        return ""


@bp.route("/api/cotacoes/<ticker>", methods=["GET"])
@login_required
def cotacao(ticker: str):
    """Retorna cotação atual de um ativo."""
    result = buscar_cotacao_ativo(ticker.upper(), token=_get_brapi_token())
    if not result:
        return jsonify({"ok": False, "error": "Cotação não encontrada"}), 404
    return jsonify({"ok": True, **result})


@bp.route("/api/patrimonio/<int:pid>/atualizar_cotacao", methods=["POST"])
@login_required
def atualizar_cotacao_patrimonio(pid: int):
    """Atualiza o valor de um item de patrimônio com base na cotação atual."""
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    ticker = (data.get("ticker") or "").strip().upper()
    quantidade = float(data.get("quantidade") or 0)

    if not ticker:
        return jsonify({"ok": False, "error": "ticker obrigatório"}), 400

    cotacao_data = buscar_cotacao_ativo(ticker, token=_get_brapi_token())
    if not cotacao_data:
        return jsonify({"ok": False, "error": f"Cotação não encontrada para {ticker}"}), 404

    preco = cotacao_data["preco"]
    valor_total = preco * quantidade if quantidade > 0 else preco
    valor_centavos = int(round(valor_total * 100))

    with get_db_connection() as conn:
        item = conn.execute(
            "SELECT id FROM patrimonio WHERE id = ? AND usuario_id = ?",
            (pid, uid)
        ).fetchone()
        if not item:
            return jsonify({"ok": False, "error": "Item não encontrado"}), 404

        conn.execute(
            "UPDATE patrimonio SET valor = ?, data_atualizacao = ? WHERE id = ? AND usuario_id = ?",
            (valor_centavos, datetime.now().strftime("%Y-%m-%d"), pid, uid)
        )
        if ticker:
            conn.execute(
                "UPDATE patrimonio SET instituicao = COALESCE(NULLIF(instituicao,''), ?) "
                "WHERE id = ? AND usuario_id = ?",
                (ticker, pid, uid)
            )
        conn.commit()

    return jsonify({
        "ok": True,
        "ticker": ticker,
        "preco": preco,
        "quantidade": quantidade,
        "valor_total": round(valor_total, 2),
        "variacao_pct": cotacao_data.get("variacao_pct", 0),
        "fonte": cotacao_data.get("fonte", ""),
    })


@bp.route("/api/cotacoes/batch", methods=["POST"])
@login_required
def cotacoes_batch():
    """Busca cotações para múltiplos tickers de uma vez."""
    data = request.get_json(silent=True) or {}
    tickers = [t.strip().upper()
               for t in (data.get("tickers") or []) if t.strip()][:20]

    results = {}
    for ticker in tickers:
        try:
            r = buscar_cotacao_ativo(ticker, token=_get_brapi_token())
            if r:
                results[ticker] = r
        except Exception as e:
            log.warning(f"[Cotações] Erro para {ticker}: {e}")

    return jsonify({"ok": True, "cotacoes": results})
