from __future__ import annotations

import logging
_log = logging.getLogger(__name__)
import time
from flask import Blueprint, jsonify
from flask_login import current_user, login_required
from services_v21_additions import buscar_cotacao_ativo

bp = Blueprint("moedas", __name__)

MOEDAS_SUPORTADAS = {
    "BRL": {"nome": "Real Brasileiro", "simbolo": "R$", "ticker": None},
    "USD": {"nome": "Dólar Americano", "simbolo": "$", "ticker": "USDBRL=X"},
    "EUR": {"nome": "Euro", "simbolo": "€", "ticker": "EURBRL=X"},
    "BTC": {"nome": "Bitcoin", "simbolo": "₿", "ticker": "BTC-BRL"},
    "GBP": {"nome": "Libra Esterlina", "simbolo": "£", "ticker": "GBPBRL=X"},
    "ARS": {"nome": "Peso Argentino", "simbolo": "$", "ticker": "ARSBRL=X"},
}

# FIX INFRA-001: Cache em memória para evitar bloqueio por excesso de requisições (Rate Limit)
_CACHE_COTACAO = {}
_CACHE_TTL_SEGUNDOS = 3600  # Cotações duram 1 hora na memória


@bp.route("/api/moedas")
@login_required
def listar_moedas():
    return jsonify(MOEDAS_SUPORTADAS)


@bp.route("/api/moedas/cotacao/<moeda>")
@login_required
def cotacao_moeda(moeda: str):
    moeda = moeda.upper()
    info = MOEDAS_SUPORTADAS.get(moeda)
    
    if not info or not info["ticker"]:
        return jsonify({
            "moeda": moeda, 
            "taxa": 1.0, 
            "simbolo": info["simbolo"] if info else "", 
            "brl": True
        })
        
    # Verifica se já temos a cotação em cache e se ainda é válida
    agora = time.time()
    if moeda in _CACHE_COTACAO:
        cache_tempo = _CACHE_COTACAO[moeda]["tempo"]
        if (agora - cache_tempo) < _CACHE_TTL_SEGUNDOS:
            return jsonify(_CACHE_COTACAO[moeda]["dados"])

    from settings import BRAPI_TOKEN
    result = buscar_cotacao_ativo(info["ticker"], token=BRAPI_TOKEN)
    
    if result:
        # 🚀 NOVIDADE: Adicionado Símbolo e Variação Diária (Trending)
        dados_resposta = {
            "moeda": moeda, 
            "taxa": result["preco"], 
            "nome": info["nome"],
            "simbolo": info["simbolo"],
            "variacao_pct": result.get("variacao_pct", 0.0)
        }
        
        # Salva no Cache
        _CACHE_COTACAO[moeda] = {
            "tempo": agora,
            "dados": dados_resposta
        }
        
        return jsonify(dados_resposta)
        
    return jsonify({"moeda": moeda, "taxa": None, "erro": "Cotação não disponível"})