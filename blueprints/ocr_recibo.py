from __future__ import annotations
import base64, re
from datetime import date
from flask import Blueprint, jsonify, request, render_template
from flask_login import current_user, login_required
from database import get_db_connection
from common import _inserir_lancamento, _validar_categoria_subcategoria
from services import _centavos_to_reais, _safe_ymd, _normalizar_valor_por_categoria

import logging
_log = logging.getLogger(__name__)

bp = Blueprint("ocr_recibo", __name__)

def _ocr_disponivel() -> bool:
    try:
        import pytesseract
        from PIL import Image
        return True
    except ImportError:
        _log.warning('[ocr_recibo] Erro silencioso em: return True')
        return False

def _extrair_dados_recibo(img_bytes: bytes, conn=None, uid: int=0) -> dict:
    """Extrai dados de recibo/nota fiscal via OCR."""
    try:
        import pytesseract
        from PIL import Image
        import io
        img = Image.open(io.BytesIO(img_bytes))
        texto = pytesseract.image_to_string(img, lang="por")
        linhas = [l.strip() for l in texto.split("\n") if l.strip()]

        valor = None
        for linha in linhas:
            m = re.search(r'(?:total|valor|R\$)\s*:?\s*R?\$?\s*([\d.,]+)', linha, re.IGNORECASE)
            if m:
                raw = m.group(1).replace(".", "").replace(",", ".")
                try:
                    valor = int(float(raw) * 100)
                    break
                except Exception as _e:
                    _log.warning('[ocr_recibo] Erro silenciado (linha ~38): %s', _e)  # auto-logged
                    pass

        data_str = date.today().isoformat()
        for linha in linhas:
            m = re.search(r'(\d{2})[/\-.](\d{2})[/\-.](\d{4})', linha)
            if m:
                data_str = f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
                break

        descricao = ""
        for linha in linhas[:5]:
            if not re.search(r'\d{2}/\d{2}/\d{4}', linha) and len(linha) > 3:
                descricao = linha[:80]
                break
                
        resultado = {
            "valor": valor,
            "data": data_str,
            "descricao": descricao or "Compra",
            "texto_completo": texto[:500],
        }

        if conn and uid and descricao and valor:
            try:
                from services_v21_additions import sugerir_categoria_alta_confianca
                sug = sugerir_categoria_alta_confianca(conn, uid, descricao, valor, limiar=0.8)
                if sug and sug.get("id_categoria"):
                    resultado["id_categoria"] = sug["id_categoria"]
                    resultado["nome_categoria"] = sug["nome_categoria"]
            except Exception as _e:
                _log.warning('[ocr_recibo] Erro silenciado (linha ~68): %s', _e)  # auto-logged
                pass

        return resultado
    except Exception as e:
        _log.warning('[ocr_recibo] Erro em return resultado: %s', e)
        return {"erro": str(e)}

# ROTA GET: Abre a tela HTML (Resolve o Erro 405)
@bp.route("/ocr", methods=["GET"])
@login_required
def analisar():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        cats = conn.execute("SELECT id, nome, tipo FROM categorias WHERE (usuario_id=? OR usuario_id IS NULL) AND ativo=1 ORDER BY nome", (uid,)).fetchall()
        contas = conn.execute("SELECT id, nome FROM contas WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall()
    return render_template("ocr_recibo.html", categorias=[dict(c) for c in cats], contas=[dict(c) for c in contas])

# ROTA POST: Processa a imagem via OCR
@bp.route("/api/ocr/processar", methods=["POST"])
@login_required
def api_processar():
    if not _ocr_disponivel():
        return jsonify({"erro": "OCR não disponível no servidor. Instale pytesseract e Tesseract-OCR."}), 503
        
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    img_b64 = data.get("imagem")
    
    if not img_b64:
        return jsonify({"erro": "Imagem obrigatória."}), 400
        
    try:
        if "," in img_b64:
            img_b64 = img_b64.split(",", 1)[1]
        img_bytes = base64.b64decode(img_b64)
    except Exception:
        _log.warning('[ocr_recibo] Erro silencioso em: img_bytes = base64.b64decode(img_b64)')
        return jsonify({"erro": "Imagem inválida."}), 400
        
    with get_db_connection() as conn:
        resultado = _extrair_dados_recibo(img_bytes, conn, uid)
        
    if "erro" in resultado:
        return jsonify(resultado), 500
        
    return jsonify(resultado)

@bp.route("/api/ocr/salvar", methods=["POST"])
@login_required
def salvar():
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    
    try:
        valor = int(data.get("valor") or 0)
    except (ValueError, TypeError):
        _log.warning('[ocr_recibo] Erro silencioso em: valor = int(data.get(valor) or 0)')
        return jsonify({"erro": "Valor inválido."}), 400
        
    descricao = (data.get("descricao") or "Compra via OCR").strip()
    data_comp = _safe_ymd(data.get("data") or date.today().isoformat())
    id_categoria = data.get("id_categoria")
    meio = data.get("meio_pagamento") or ""
    
    if not valor or valor == 0:
        return jsonify({"erro": "Valor obrigatório."}), 400
        
    with get_db_connection() as conn:
        id_cat, sub_id = _validar_categoria_subcategoria(conn, uid, str(id_categoria) if id_categoria else None, None)
        valor_norm = _normalizar_valor_por_categoria(conn, id_cat, valor)
        
        _inserir_lancamento(
            conn, uid, valor_norm, descricao, None,
            int(id_cat) if id_cat else None, sub_id,
            meio, data_comp, None, None, "SIM", 0
        )
        conn.commit()
        
    return jsonify({"ok": True, "mensagem": f"Lançamento '{descricao}' salvo com sucesso!"})