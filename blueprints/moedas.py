from __future__ import annotations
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
        return jsonify({"moeda": moeda, "taxa": 1.0, "brl": True})
    from settings import BRAPI_TOKEN
    result = buscar_cotacao_ativo(info["ticker"], token=BRAPI_TOKEN)
    if result:
        return jsonify({"moeda": moeda, "taxa": result["preco"], "nome": info["nome"]})
    return jsonify({"moeda": moeda, "taxa": None, "erro": "Cotação não disponível"})
