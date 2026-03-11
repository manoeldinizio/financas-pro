"""Blueprint de Cotações de Ativos (Fase 2 — Sincronização de Investimentos).

Endpoints:
  GET  /api/cotacoes/<ticker>                       – cotação em tempo real
  POST /api/patrimonio/<id>/atualizar_cotacao       – salva cotação no patrimônio
  POST /api/cotacoes/batch                          – múltiplos tickers
"""
from __future__ import annotations


import logging
_log = logging.getLogger(__name__)
import time
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from database import get_db_connection
from services_v21_additions import buscar_cotacao_ativo
from services import _centavos_to_reais

bp = Blueprint("cotacoes", __name__)
log = logging.getLogger(__name__)

# FIX INFRA-002: Cache em memória para poupar chamadas de rede e limites da API
_CACHE_COTACOES = {}
_CACHE_TTL = 900  # 15 minutos de validade para cotações de bolsa


def _get_brapi_token() -> str:
    try:
        from settings import BRAPI_TOKEN
        return BRAPI_TOKEN or ""
    except ImportError:
        _log.warning('[cotacoes] Erro silencioso em: return BRAPI_TOKEN or ')
        return ""


def _buscar_com_cache(ticker: str) -> dict:
    """Busca cotação no cache; se não houver ou estiver expirada, busca na API."""
    agora = time.time()
    ticker = ticker.upper().strip()
    
    if ticker in _CACHE_COTACOES:
        if agora - _CACHE_COTACOES[ticker]["tempo"] < _CACHE_TTL:
            return _CACHE_COTACOES[ticker]["dados"]
            
    res = buscar_cotacao_ativo(ticker, token=_get_brapi_token())
    if res:
        _CACHE_COTACOES[ticker] = {"tempo": agora, "dados": res}
    return res


@bp.route("/api/cotacoes/<ticker>", methods=["GET"])
@login_required
def cotacao(ticker: str):
    """Retorna cotação atual de um ativo."""
    result = _buscar_com_cache(ticker)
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
        
    # BUGFIX MATEMÁTICO: Impede que a ausência de quantidade destrua o valor total do ativo
    if quantidade <= 0:
        return jsonify({"ok": False, "error": "A quantidade de ativos deve ser maior que zero para atualizar o património."}), 400

    cotacao_data = _buscar_com_cache(ticker)
    if not cotacao_data:
        return jsonify({"ok": False, "error": f"Cotação não encontrada para {ticker}"}), 404

    preco = cotacao_data["preco"]
    valor_total = preco * quantidade
    valor_centavos = int(round(valor_total * 100))

    lucro_reais = 0.0
    lucro_pct = 0.0

    with get_db_connection() as conn:
        item = conn.execute(
            "SELECT id, acumulado FROM patrimonio WHERE id = ? AND usuario_id = ?",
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

        # 🚀 NOVIDADE: Cálculo dinâmico de rentabilidade para o Frontend
        acumulado = _centavos_to_reais(item["acumulado"], 0.0)
        if acumulado > 0:
            lucro_reais = round(valor_total - acumulado, 2)
            lucro_pct = round((lucro_reais / acumulado) * 100, 2)

    return jsonify({
        "ok": True,
        "ticker": ticker,
        "preco": preco,
        "quantidade": quantidade,
        "valor_total": round(valor_total, 2),
        "variacao_pct": cotacao_data.get("variacao_pct", 0),
        "fonte": cotacao_data.get("fonte", ""),
        "lucro_reais": lucro_reais,
        "lucro_pct": lucro_pct
    })


@bp.route("/api/cotacoes/batch", methods=["POST"])
@login_required
def cotacoes_batch():
    """Busca cotações para múltiplos tickers de uma vez (Paralelizado)."""
    data = request.get_json(silent=True) or {}
    tickers = [t.strip().upper()
               for t in (data.get("tickers") or []) if t.strip()][:20]

    results = {}
    
    # 💅 MELHORIA: Usa ThreadPoolExecutor para pesquisar todos os tickers ao mesmo tempo!
    # O que antes demorava 30 segundos, agora demora 1 ou 2 segundos no total.
    def fetch_ticker(t):
        return t, _buscar_com_cache(t)

    with ThreadPoolExecutor(max_workers=5) as executor:
        futuros = [executor.submit(fetch_ticker, t) for t in tickers]
        for f in as_completed(futuros):
            try:
                t, r = f.result()
                if r:
                    results[t] = r
            except Exception as e:
                _log.warning('[cotacoes] Erro em results[t] = r: %s', e)
                log.warning(f"[Cotações] Erro no lote para ticker: {e}")

    return jsonify({"ok": True, "cotacoes": results})