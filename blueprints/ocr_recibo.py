from __future__ import annotations
import base64, re
from datetime import date
from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required
from database import get_db_connection
from common import _inserir_lancamento, _validar_categoria_subcategoria
from services import _centavos_to_reais, _safe_ymd

bp = Blueprint("ocr_recibo", __name__)


def _ocr_disponivel() -> bool:
    try:
        import pytesseract
        from PIL import Image
        return True
    except ImportError:
        return False


def _extrair_dados_recibo(img_bytes: bytes) -> dict:
    """Extrai dados de recibo/nota fiscal via OCR."""
    try:
        import pytesseract
        from PIL import Image
        import io
        img = Image.open(io.BytesIO(img_bytes))
        texto = pytesseract.image_to_string(img, lang="por")
        linhas = [l.strip() for l in texto.split("\n") if l.strip()]

        # Extrai valor
        valor = None
        for linha in linhas:
            m = re.search(r'(?:total|valor|R\$)\s*:?\s*R?\$?\s*([\d.,]+)', linha, re.IGNORECASE)
            if m:
                raw = m.group(1).replace(".", "").replace(",", ".")
                try:
                    valor = int(float(raw) * 100)
                    break
                except Exception:
                    pass

        # Extrai data
        data_str = date.today().isoformat()
        for linha in linhas:
            m = re.search(r'(\d{2})[/\-.](\d{2})[/\-.](\d{4})', linha)
            if m:
                data_str = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
                break

        # Extrai estabelecimento (primeiras linhas não numéricas)
        descricao = ""
        for linha in linhas[:5]:
            if not re.search(r'\d{2}/\d{2}/\d{4}', linha) and len(linha) > 3:
                descricao = linha[:80]
                break

        return {
            "valor": valor,
            "data": data_str,
            "descricao": descricao or "Compra",
            "texto_completo": texto[:500],
        }
    except Exception as e:
        return {"erro": str(e)}


@bp.route("/api/ocr/analisar", methods=["POST"])
@login_required
def analisar():
    if not _ocr_disponivel():
        return jsonify({"erro": "OCR não disponível. Instale pytesseract e Pillow."}), 503
    data = request.get_json(silent=True) or {}
    img_b64 = data.get("imagem")
    if not img_b64:
        return jsonify({"erro": "Imagem obrigatória."}), 400
    try:
        img_bytes = base64.b64decode(img_b64)
    except Exception:
        return jsonify({"erro": "Imagem inválida."}), 400
    resultado = _extrair_dados_recibo(img_bytes)
    if "erro" in resultado:
        return jsonify(resultado), 500
    return jsonify(resultado)


@bp.route("/api/ocr/salvar", methods=["POST"])
@login_required
def salvar():
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    valor = data.get("valor")
    descricao = (data.get("descricao") or "Compra").strip()
    data_comp = _safe_ymd(data.get("data") or date.today().isoformat())
    id_categoria = data.get("id_categoria")
    meio = data.get("meio_pagamento") or ""
    if not valor:
        return jsonify({"erro": "Valor obrigatório."}), 400
    with get_db_connection() as conn:
        id_cat, sub_id = _validar_categoria_subcategoria(
            conn, uid, str(id_categoria) if id_categoria else None, None
        )
        _inserir_lancamento(
            conn, uid, -abs(int(valor)), descricao, None,
            int(id_cat) if id_cat else None, sub_id,
            meio, data_comp, None, None, "SIM", 0
        )
        conn.commit()
    return jsonify({"ok": True, "mensagem": f"'{descricao}' salvo com sucesso!"})
