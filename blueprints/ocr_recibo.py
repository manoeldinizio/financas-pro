from __future__ import annotations
import base64, re
from datetime import date
from flask import Blueprint, jsonify, request, render_template, redirect, url_for
from flask_login import current_user, login_required
from database import get_db_connection
from common import _fetch_categorias_visiveis
from common import _inserir_lancamento, _validar_categoria_subcategoria
from services import _centavos_to_reais, _safe_ymd, _normalizar_valor_por_categoria, _parse_centavos
from flow_utils import criar_recorrencia, dia_referencia_para_recorrencia, normalizar_meio_pagamento
from services_v21_additions import sugerir_categoria_alta_confianca, sugerir_contexto_operacional, registrar_feedback_categorizacao, registrar_feedback_operacional, construir_meta_sugestao

from ai_services import categorizar_lote

import logging
import requests
_log = logging.getLogger(__name__)

bp = Blueprint("ocr_recibo", __name__)


def _carregar_cfg_ai(conn, uid: int) -> dict:
    row = conn.execute(
        "SELECT ai_habilitada, ai_provider, ai_model, ai_scope FROM configuracoes WHERE usuario_id=?",
        (uid,)
    ).fetchone()
    if not row:
        return {"ai_habilitada": 0, "ai_provider": "off", "ai_model": "", "ai_scope": "aggregates"}
    return {
        "ai_habilitada": int(row["ai_habilitada"] or 0),
        "ai_provider": row["ai_provider"] or "off",
        "ai_model": row["ai_model"] or "",
        "ai_scope": row["ai_scope"] or "aggregates",
    }


def _parse_valor_ocr(value) -> int:
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return _parse_centavos(value)
    s = str(value).strip()
    if not s:
        return 0
    if any(ch in s for ch in ',.') or 'R$' in s or 'r$' in s or ' ' in s:
        return _parse_centavos(s)
    if s.lstrip('-').isdigit():
        return int(s)
    return _parse_centavos(s)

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
                sug = sugerir_categoria_alta_confianca(conn, uid, descricao, valor, limiar=0.8)
                if (not sug or not sug.get("id_categoria")):
                    cfg_ai = _carregar_cfg_ai(conn, uid)
                    resp_ai = categorizar_lote(
                        conn, uid,
                        [{"id": 1, "descricao": descricao, "valor": valor}],
                        cfg_ai,
                        tipo_preferido='despesa',
                    )
                    sugestoes = resp_ai.get('sugestoes') or []
                    if sugestoes:
                        sug = {
                            "id_categoria": sugestoes[0].get("id_categoria"),
                            "id_subcategoria": sugestoes[0].get("id_subcategoria"),
                            "fonte_categoria": "ia",
                            "confianca": 0.75,
                        }
                if sug and sug.get("id_categoria"):
                    resultado["id_categoria"] = sug["id_categoria"]
                    resultado["id_subcategoria"] = sug.get("id_subcategoria")
                    row_cat = conn.execute("SELECT c.nome AS cat_nome, s.nome AS sub_nome FROM categorias c LEFT JOIN subcategorias s ON s.id = ? WHERE c.id = ?", (sug.get("id_subcategoria"), sug["id_categoria"])).fetchone()
                    if row_cat:
                        resultado["nome_categoria"] = row_cat["cat_nome"]
                        resultado["nome_subcategoria"] = row_cat["sub_nome"]
                        resultado["trilha_categoria"] = f"{row_cat['cat_nome']} › {row_cat['sub_nome']}" if row_cat["sub_nome"] else row_cat["cat_nome"]
                    resultado["ai_feedback"] = {
                        "id_categoria_sugerida": sug["id_categoria"],
                        "id_subcategoria_sugerida": sug.get("id_subcategoria"),
                        "fonte_sugestao": sug.get("fonte_categoria") or "ocr",
                        "confianca_sugestao": sug.get("confianca") or 0.0,
                    }
                    resultado["fonte_categoria"] = sug.get("fonte_categoria") or "ocr"
                    resultado["confianca"] = sug.get("confianca") or 0.0
                    resultado["auto_aprovavel"] = bool(sug.get("auto_aprovavel"))
                    resultado["convergencia_categoria"] = sug.get("convergencia_categoria") or 0.0
                    resultado["evidencias_categoria"] = sug.get("evidencias_categoria") or 0
                op = sugerir_contexto_operacional(conn, uid, descricao, valor)
                meta = construir_meta_sugestao(resultado, op)
                resultado.update({
                    "meio_pagamento_sugerido": op.get("meio_pagamento_sugerido"),
                    "meio_nome_sugerido": op.get("meio_nome_sugerido"),
                    "periodicidade_recorrencia": op.get("periodicidade_recorrencia") or "",
                    "debito_automatico": bool(op.get("debito_automatico")),
                    "possivel_transferencia": bool(op.get("possivel_transferencia")),
                    "conta_origem_nome": op.get("conta_origem_nome"),
                    "conta_destino_nome": op.get("conta_destino_nome"),
                    "fonte_operacional": op.get("fonte_operacional") or "",
                    "confianca_operacional": op.get("confianca_operacional") or 0.0,
                    "convergencia_operacional": op.get("convergencia_operacional") or 0.0,
                    "evidencias_operacionais": op.get("evidencias_operacionais") or 0,
                    **meta,
                })
            except Exception as _e:
                _log.warning('[ocr_recibo] Erro silenciado (linha ~68): %s', _e)  # auto-logged
                pass

        return resultado
    except Exception as e:
        _log.warning('[ocr_recibo] Erro em return resultado: %s', e)
        return {"erro": str(e)}

# ROTA GET: Abre a tela HTML (Resolve o Erro 405)
@bp.route("/ocr", methods=["GET"])
@bp.route("/ocr-recibo", methods=["GET"])
@login_required
def analisar():
    wants_pwa = str(request.args.get("pwa") or "").strip().lower() in {"1", "true", "yes", "sim"}
    if wants_pwa:
        return redirect(url_for('lancamentos.lancar_rapido', aba='assistente', modo='lancar', acao='foto', legacy='ocr'))

    uid = int(current_user.id)
    with get_db_connection() as conn:
        cats = _fetch_categorias_visiveis(conn, uid)
        contas = conn.execute("SELECT id, nome FROM contas WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall()
        cartoes = conn.execute("SELECT id, nome FROM cartoes WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall()
    return render_template("ocr_recibo.html", categorias=[dict(c) for c in cats], contas=[dict(c) for c in contas], cartoes=[dict(c) for c in cartoes])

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
    except (requests.exceptions.RequestException, ConnectionError, TimeoutError):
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
        valor = _parse_valor_ocr(data.get("valor"))
    except (ValueError, TypeError):
        _log.warning('[ocr_recibo] Erro silencioso em: valor = _parse_valor_ocr(data.get(valor))')
        return jsonify({"erro": "Valor inválido."}), 400
        
    descricao = (data.get("descricao") or "Compra via OCR").strip()
    data_comp = _safe_ymd(data.get("data") or date.today().isoformat())
    id_categoria = data.get("id_categoria")
    id_subcategoria = data.get("id_subcategoria")
    meio = normalizar_meio_pagamento(data.get("meio_pagamento") or "")
    periodicidade_recorrencia = (data.get("periodicidade_recorrencia") or "").strip().lower()
    debito_automatico = 1 if data.get("debito_automatico") else 0
    ai_feedback = data.get("ai_feedback") if isinstance(data.get("ai_feedback"), dict) else None
    
    if not valor or valor == 0:
        return jsonify({"erro": "Valor obrigatório."}), 400
        
    with get_db_connection() as conn:
        feedback_operacional = None
        try:
            feedback_operacional = sugerir_contexto_operacional(conn, uid, descricao, abs(int(valor or 0)), meio_atual=meio)
        except Exception as _e_feedback_oper:
            _log.debug('[ocr_recibo] sugestao operacional salvar: %s', _e_feedback_oper)
        id_cat, sub_id = _validar_categoria_subcategoria(conn, uid, str(id_categoria) if id_categoria else None, str(id_subcategoria) if id_subcategoria else None)
        valor_norm = _normalizar_valor_por_categoria(conn, id_cat, valor)
        
        lanc_id = _inserir_lancamento(
            conn, uid, valor_norm, descricao, None,
            int(id_cat) if id_cat else None, sub_id,
            meio, data_comp, None, None, "SIM", 0
        )
        if periodicidade_recorrencia in {"mensal", "semanal", "anual"}:
            dia_venc, dia_semana, mes_vencimento = dia_referencia_para_recorrencia(data_comp, periodicidade_recorrencia)
            try:
                criar_recorrencia(conn, uid, descricao=descricao, valor_centavos=valor_norm, id_categoria=int(id_cat) if id_cat else None, id_subcategoria=sub_id, meio_pagamento=meio, dia_vencimento=dia_venc, frequencia=periodicidade_recorrencia, debito_automatico=debito_automatico, dia_semana=dia_semana, mes_vencimento=mes_vencimento)
                conn.execute("UPDATE lancamentos SET recorrente=1, periodicidade=? WHERE id=? AND usuario_id=?", (periodicidade_recorrencia, int(lanc_id), uid))
            except Exception as _e:
                _log.warning("[ocr_recibo] recorrencia OCR: %s", _e)
        if int(id_cat or 0):
            try:
                registrar_feedback_categorizacao(
                    conn, uid, descricao, meio, int(id_cat), sub_id,
                    id_categoria_sugerida=ai_feedback.get("id_categoria_sugerida") if ai_feedback else None,
                    id_subcategoria_sugerida=ai_feedback.get("id_subcategoria_sugerida") if ai_feedback else None,
                    fonte_sugestao=str((ai_feedback or {}).get("fonte_sugestao") or "ocr"),
                    confianca_sugestao=(ai_feedback or {}).get("confianca_sugestao"),
                    canal="ocr",
                )
            except Exception as _e_feedback:
                _log.warning("[ocr_recibo] feedback OCR: %s", _e_feedback)
        try:
            registrar_feedback_operacional(
                conn, uid, descricao,
                meio_aplicado=meio,
                periodicidade_aplicada=periodicidade_recorrencia,
                debito_automatico_aplicado=bool(debito_automatico),
                transferencia_aplicada=False,
                sugestao=feedback_operacional,
                canal='ocr',
            )
        except Exception as _e_feedback_oper:
            _log.debug('[ocr_recibo] feedback operacional: %s', _e_feedback_oper)
        conn.commit()
        
    return jsonify({"ok": True, "mensagem": f"Lançamento '{descricao}' salvo com sucesso!"})