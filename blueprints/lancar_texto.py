"""
blueprints/lancar_texto.py — Lançamento por Linguagem Natural (v26)
Inspirado no GranAI: "Comprei 40 reais de pão e leite no débito hoje"
→ extrai valor, categoria, meio de pagamento, data, PARCELAS e salva automaticamente.
"""
from __future__ import annotations

import logging
import re
import json
from datetime import datetime, date, timedelta, timezone
from typing import Optional, Dict, Any

from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required

from database import get_db_connection, ensure_defensive_schema_compatibility, registrar_fallback_schema
from services import _centavos_to_reais, _safe_ymd, _parse_centavos, _normalizar_valor_por_categoria, _add_months
from common import _fetch_categorias_visiveis
from common import _inserir_lancamento, _validar_categoria_subcategoria, registrar_auditoria
from flow_utils import normalizar_meio_pagamento, criar_recorrencia, dia_referencia_para_recorrencia
from services_v21_additions import sugerir_categoria_alta_confianca, sugerir_contexto_operacional, registrar_feedback_categorizacao, registrar_feedback_operacional, construir_meta_sugestao
from settings import APP_VERSION
from ai_services import categorizar_lote
from implantacao_snapshots import table_cols

_log = logging.getLogger(__name__)

bp = Blueprint("lancar_texto", __name__)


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


def _parse_valor_salvar(value) -> int:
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


def _cartoes_ativos_where(conn, *, alias: str = '') -> str:
    cols = table_cols(conn, 'cartoes', contexto='lancar_texto:cartoes_ativos')
    prefix = f"{alias}." if alias else ""
    if 'ativo' in cols:
        return f"COALESCE({prefix}ativo,1)=1"
    registrar_fallback_schema(
        'lancar_texto:cartoes:ativo',
        'Fallback de schema antigo em lançamento por texto: coluna ausente cartoes.ativo; buscando primeiro cartão sem filtrar ativo.',
    )
    return '1=1'


# ─────────────────────────────────────────────────────────────────────────────
# Mapa de palavras-chave para categorias (português BR/PT)
# ─────────────────────────────────────────────────────────────────────────────
CATEGORIA_PALAVRAS: Dict[str, list] = {
    "Alimentação": [
        "pão", "leite", "mercado", "supermercado", "padaria", "açougue", "feira",
        "restaurante", "lanche", "pizza", "hamburguer", "ifood", "uber eats",
        "rappi", "comida", "alimento", "café", "churrasco", "marmita",
        "hortifruti", "verdura", "fruta", "carne", "frango", "peixe",
        "sorvete", "doce", "salgado", "bebida", "refrigerante", "suco",
        "jantar", "almoço", "café da manhã", "pequeno almoço"
    ],
    "Transporte": [
        "uber", "99", "táxi", "taxi", "gasolina", "combustível", "posto",
        "ônibus", "metro", "trem", "comboio", "passagem", "bilhete", "estacionamento",
        "pedágio", "portagem", "multa", "ipva", "seguro auto", "revisão carro",
        "oficina", "mecânico", "pneu", "óleo",
    ],
    "Saúde": [
        "farmácia", "remédio", "medicamento", "médico", "consulta", "dentista",
        "exame", "hospital", "plano de saúde", "academia", "gym", "ginásio", "fisio",
        "psicólogo", "psicóloga", "terapia", "óculos", "ótica",
    ],
    "Educação": [
        "escola", "faculdade", "universidade", "curso", "livro", "apostila",
        "material escolar", "mensalidade", "concurso", "cursinho",
        "aula", "professor", "tutoria", "inglês", "idioma",
    ],
    "Casa": [
        "aluguel", "renda", "condomínio", "iptu", "água", "luz", "energia",
        "gás", "internet", "tv a cabo", "streaming", "reforma",
        "material de construção", "faxina", "faxineira", "diarista",
        "mobília", "móvel", "eletrodoméstico",
    ],
    "Lazer": [
        "cinema", "teatro", "show", "ingresso", "bilhete", "viagem", "hotel",
        "pousada", "airbnb", "passeio", "parque", "clube", "game", "jogo",
        "playstation", "netflix", "spotify", "amazon prime", "disney",
        "hobby", "artesanato",
    ],
    "Vestuário": [
        "roupa", "calçado", "tênis", "camisa", "calça", "sapato",
        "bolsa", "acessório", "moda", "loja", "shopping", "centro comercial"
    ],
    "Receita": [
        "salário", "ordenado", "pagamento", "freela", "freelance", "venda",
        "recebimento", "rendimento", "transferência recebida",
        "pix recebido", "depósito",
    ],
}

# Sinônimos de meios de pagamento
MEIOS_SINONIMOS: Dict[str, list] = {
    "debito": ["débito", "debito", "cartão de débito", "no débito"],
    "credito": ["crédito", "credito", "cartão", "cartão de crédito", "no crédito"],
    "pix": ["pix", "transferência", "transferencia", "ted", "doc", "mbway"],
    "dinheiro": ["dinheiro", "espécie", "especie", "cash", "numerário"],
}


# ─────────────────────────────────────────────────────────────────────────────
# Parser de linguagem natural
# ─────────────────────────────────────────────────────────────────────────────

def _extrair_valor(texto: str) -> Optional[int]:
    """Extrai valor monetário à prova de falhas (suporta milhares), retorna cêntimos."""
    padroes = [
        r'r\$\s*([\d.,]+)',          # R$ 1.200,00
        r'€\s*([\d.,]+)',            # € 1.200,00
        r'([\d.,]+)\s*reais?',       # 40,50 reais
        r'([\d.,]+)\s*euros?',       # 40,50 euros
        r'([\d.,]+)\s*r\$',          # 40 R$
        r'\b(\d{1,3}(?:\.\d{3})*(?:,\d{2})?)\b'  # Número isolado (1.200,50)
    ]
    texto_lower = texto.lower()
    for padrao in padroes:
        m = re.search(padrao, texto_lower)
        if m:
            val = _parse_centavos(m.group(1))
            if val and val > 0:
                return val
    return None


def _extrair_parcelas(texto: str) -> int:
    """🚀 NOVIDADE: Deteção de parcelamento no texto natural."""
    m = re.search(r'\b(?:em\s+)?(\d+)\s*[xX]\b', texto)
    if m: 
        return max(1, int(m.group(1)))
    m = re.search(r'\b(\d+)\s*vezes\b', texto, re.IGNORECASE)
    if m: 
        return max(1, int(m.group(1)))
    return 1

def _detectar_recorrencia(texto: str) -> str:
    t = (texto or "").lower()
    if re.search(r"(toda\s+semana|semanalmente|todo\s+sábado|todo\s+domingo|todo\s+segunda|todo\s+terça|todo\s+quarta|todo\s+quinta|todo\s+sexta)", t):
        return "semanal"
    if re.search(r"(todo\s+ano|anualmente|a cada ano)", t):
        return "anual"
    if re.search(r"(todo\s+m[eê]s|mensalmente|assinatura|recorrente|debito automatico|débito automático)", t):
        return "mensal"
    return ""


def _detectar_debito_automatico(texto: str) -> bool:
    t = (texto or "").lower()
    return any(expr in t for expr in ["débito automático", "debito automatico", "auto débito", "autodebito", "em débito"])


def _extrair_data(texto: str) -> str:
    hoje = date.today()
    texto_lower = texto.lower()

    if "hoje" in texto_lower: return hoje.isoformat()
    if "ontem" in texto_lower: return (hoje - timedelta(days=1)).isoformat()
    if "anteontem" in texto_lower: return (hoje - timedelta(days=2)).isoformat()

    m = re.search(r'\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b', texto)
    if m:
        d, mo = int(m.group(1)), int(m.group(2))
        y = int(m.group(3)) if m.group(3) else hoje.year
        if y < 100: y += 2000
        try: return date(y, mo, d).isoformat()
        except ValueError: pass

    meses = {
        "janeiro": 1, "fevereiro": 2, "março": 3, "abril": 4,
        "maio": 5, "junho": 6, "julho": 7, "agosto": 8,
        "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
    }
    for nome_mes, num_mes in meses.items():
        m = re.search(rf'\b(\d{{1,2}})\s+(?:de\s+)?{nome_mes}\b', texto_lower)
        if m:
            try: return date(hoje.year, num_mes, int(m.group(1))).isoformat()
            except ValueError: pass

    return hoje.isoformat()


def _extrair_categoria_id(texto: str, conn, uid: int) -> Optional[int]:
    texto_lower = texto.lower()

    regras = conn.execute("SELECT padrao, operador, id_categoria FROM regras_categorizacao WHERE usuario_id=? AND ativo=1 ORDER BY prioridade", (uid,)).fetchall()
    for regra in regras:
        try:
            padrao, op = str(regra["padrao"]), str(regra["operador"])
            if op == "contains" and padrao.lower() in texto_lower: return int(regra["id_categoria"]) if regra["id_categoria"] else None
            elif op == "startswith" and texto_lower.startswith(padrao.lower()): return int(regra["id_categoria"]) if regra["id_categoria"] else None
            elif op == "regex" and re.search(padrao, texto_lower, re.IGNORECASE): return int(regra["id_categoria"]) if regra["id_categoria"] else None
        except Exception: continue

    cat_scores: Dict[str, int] = {}
    for cat_nome, palavras in CATEGORIA_PALAVRAS.items():
        score = sum(1 for p in palavras if p.lower() in texto_lower)
        if score > 0: cat_scores[cat_nome] = score

    if not cat_scores: return None
    melhor_cat = max(cat_scores, key=lambda k: cat_scores[k])

    row = conn.execute("SELECT id FROM categorias WHERE LOWER(nome)=LOWER(?) AND (usuario_id=? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 LIMIT 1", (melhor_cat, uid)).fetchone()
    if row: return int(row["id"])

    row = conn.execute("SELECT id FROM categorias WHERE LOWER(nome) LIKE LOWER(?) AND (usuario_id=? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 LIMIT 1", (f"%{melhor_cat}%", uid)).fetchone()
    return int(row["id"]) if row else None


def _extrair_meio_pagamento(texto: str, conn, uid: int, cartoes_disponiveis=None, contas_disponiveis=None) -> str:
    """Extrai meio de pagamento do texto natural, buscando nome do cartão/conta quando mencionado."""
    texto_lower = texto.lower()

    # FIX-2: Tenta encontrar cartão pelo nome mencionado no texto
    if cartoes_disponiveis:
        for c in cartoes_disponiveis:
            if c.get("nome", "").lower() in texto_lower:
                return f"cartao_{c['id']}"

    if any(p in texto_lower for p in MEIOS_SINONIMOS["credito"]):
        # Busca primeiro cartão ativo
        cartao = conn.execute(
            f"SELECT id FROM cartoes WHERE usuario_id=? AND {_cartoes_ativos_where(conn)} ORDER BY id LIMIT 1",
            (uid,)
        ).fetchone()
        if cartao:
            return f"cartao_{cartao['id']}"

    # FIX-2: Tenta encontrar conta pelo nome mencionado no texto
    if contas_disponiveis:
        for c in contas_disponiveis:
            if c.get("nome", "").lower() in texto_lower:
                return f"conta_{c['id']}"

    if any(p in texto_lower for p in MEIOS_SINONIMOS["pix"]) or any(p in texto_lower for p in MEIOS_SINONIMOS["debito"]):
        conta = conn.execute(
            "SELECT id FROM contas WHERE usuario_id=? ORDER BY id LIMIT 1",
            (uid,)
        ).fetchone()
        if conta:
            return f"conta_{conta['id']}"

    conta = conn.execute(
        "SELECT id FROM contas WHERE usuario_id=? ORDER BY id LIMIT 1",
        (uid,)
    ).fetchone()
    if conta:
        return f"conta_{conta['id']}"

    return "dinheiro"


def _extrair_descricao_limpa(texto: str) -> str:
    limpo = texto
    limpo = re.sub(r'r\$\s*[\d.,]+', '', limpo, flags=re.IGNORECASE)
    limpo = re.sub(r'€\s*[\d.,]+', '', limpo, flags=re.IGNORECASE)
    limpo = re.sub(r'[\d.,]+\s*(reais|euros?)', '', limpo, flags=re.IGNORECASE)
    limpo = re.sub(r'\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b', '', limpo)
    limpo = re.sub(r'\b(?:em\s+)?\d+\s*[xX]\b', '', limpo, flags=re.IGNORECASE)
    limpo = re.sub(r'\b\d+\s*vezes\b', '', limpo, flags=re.IGNORECASE)

    for palavra in ["hoje", "ontem", "anteontem"]:
        limpo = re.sub(rf'\b{palavra}\b', '', limpo, flags=re.IGNORECASE)

    for sinonimos in MEIOS_SINONIMOS.values():
        for s in sinonimos:
            limpo = re.sub(rf'\b{re.escape(s)}\b', '', limpo, flags=re.IGNORECASE)

    limpo = re.sub(r'\b(comprei|gastei|paguei|no|na|de|do|da|com|em|a|o)\b', '', limpo, flags=re.IGNORECASE)
    limpo = " ".join(limpo.split())
    return limpo.strip() or texto.strip()


def _parse_linguagem_natural(texto: str, conn, uid: int) -> Dict[str, Any]:
    contas = [dict(c) for c in conn.execute("SELECT id, nome FROM contas WHERE usuario_id=? ORDER BY id", (uid,)).fetchall()]
    cartoes = [dict(c) for c in conn.execute("SELECT id, nome FROM cartoes WHERE usuario_id=? ORDER BY id", (uid,)).fetchall()]
    valor = _extrair_valor(texto)
    data = _extrair_data(texto)
    cat_id = _extrair_categoria_id(texto, conn, uid)
    meio = _extrair_meio_pagamento(texto, conn, uid, cartoes_disponiveis=cartoes, contas_disponiveis=contas)
    descricao = _extrair_descricao_limpa(texto)
    parcelas = _extrair_parcelas(texto)
    periodicidade = _detectar_recorrencia(texto)
    debito_automatico = _detectar_debito_automatico(texto)

    receita_palavras = CATEGORIA_PALAVRAS.get("Receita", [])
    e_receita = any(p.lower() in texto.lower() for p in receita_palavras)

    if valor and not e_receita:
        valor = -abs(valor)
    elif valor and e_receita:
        valor = abs(valor)

    # 🚀 NOVIDADE: Integração Cross-Module com o motor heurístico de histórico (Jaccard)
    sub_id = None
    sub_nome = None
    trilha_categoria = None
    fonte_categoria = ''
    if not cat_id and valor:
        try:
            sug = sugerir_categoria_alta_confianca(conn, uid, descricao, abs(valor), meio_pagamento=meio)
            if sug:
                cat_id = sug.get("id_categoria")
                sub_id = sug.get("id_subcategoria")
                fonte_categoria = sug.get('fonte_categoria') or 'historico'
        except Exception as _e:
            _log.debug("[lancar_texto] sugerir_categoria_alta_confianca: %s", _e)

    if not cat_id and valor:
        try:
            cfg_ai = _carregar_cfg_ai(conn, uid)
            tipo_lancamento = 'receita' if e_receita else 'gasto'
            resp_ai = categorizar_lote(
                conn, uid,
                [{"id": 1, "descricao": descricao, "valor": abs(valor)}],
                cfg_ai,
                tipo_preferido='receita' if e_receita else 'despesa',
            )
            sugestoes = resp_ai.get('sugestoes') or []
            if sugestoes:
                sug0 = sugestoes[0]
                cat_id = sug0.get('id_categoria')
                sub_id = sug0.get('id_subcategoria')
                fonte_categoria = 'ia'
        except Exception as _e:
            _log.debug("[lancar_texto] categorizar_lote fallback: %s", _e)

    if cat_id:
        row = conn.execute("SELECT c.nome AS cat_nome, s.nome AS sub_nome FROM categorias c LEFT JOIN subcategorias s ON s.id = ? WHERE c.id=?", (sub_id, cat_id)).fetchone()
        if row:
            cat_nome = row["cat_nome"]
            sub_nome = row["sub_nome"]
            trilha_categoria = f"{cat_nome} › {sub_nome}" if sub_nome else cat_nome
        else:
            cat_nome = None
    else:
        cat_nome = None

    op = sugerir_contexto_operacional(conn, uid, descricao, abs(valor or 0), meio_atual=meio)
    if op.get('meio_pagamento_sugerido') and (meio == 'dinheiro' or op.get('auto_aprovavel_operacional')):
        meio = op['meio_pagamento_sugerido']

    if not periodicidade and op.get('periodicidade_recorrencia'):
        periodicidade = op.get('periodicidade_recorrencia') or ''
    if not debito_automatico and op.get('debito_automatico'):
        debito_automatico = True

    meio_nome = meio
    if meio.startswith("conta_"):
        try:
            cid = int(meio.split("_")[1])
            row = conn.execute("SELECT nome FROM contas WHERE id=?", (cid,)).fetchone()
            meio_nome = f"Conta: {row['nome']}" if row else meio
        except Exception as _e:
            _log.debug("[lancar_texto] lookup conta nome=%s: %s", meio, _e)
    elif meio.startswith("cartao_"):
        try:
            cid = int(meio.split("_")[1])
            row = conn.execute("SELECT nome FROM cartoes WHERE id=?", (cid,)).fetchone()
            meio_nome = f"Cartão: {row['nome']}" if row else meio
        except Exception as _e:
            _log.debug("[lancar_texto] lookup cartao nome=%s: %s", meio, _e)

    score = 0
    if valor: score += 35
    if cat_id: score += 35
    if meio and meio != "dinheiro": score += 15
    if parcelas > 1: score += 15

    score_final = min(100, max(score, int(round(max(float(sug.get('confianca') or 0) if 'sug' in locals() and sug else 0.0, float(op.get('confianca_operacional') or 0)) * 100))))
    sugestao_categoria = {
        'id_categoria': cat_id,
        'id_subcategoria': sub_id,
        'nome_categoria': cat_nome,
        'nome_subcategoria': sub_nome,
        'trilha_categoria': trilha_categoria or cat_nome,
        'fonte_categoria': fonte_categoria,
        'confianca': float((sug.get('confianca') if 'sug' in locals() and sug else 0.0) or 0.0),
        'auto_aprovavel': bool((sug.get('auto_aprovavel') if 'sug' in locals() and sug else False)),
        'convergencia_categoria': (sug.get('convergencia_categoria') if 'sug' in locals() and sug else 0.0),
        'evidencias_categoria': (sug.get('evidencias_categoria') if 'sug' in locals() and sug else 0),
    }
    meta = construir_meta_sugestao(sugestao_categoria, op)
    return {
        "valor": valor,
        "valor_reais": _centavos_to_reais(valor, 0.0) if valor else None,
        "data": data,
        "id_categoria": cat_id,
        "id_subcategoria": sub_id,
        "cat_nome": cat_nome,
        "sub_nome": sub_nome,
        "trilha_categoria": trilha_categoria or cat_nome,
        "fonte_categoria": fonte_categoria,
        "meio_pagamento": meio,
        "meio_nome": op.get('meio_nome_sugerido') or meio_nome,
        "descricao": descricao or texto[:100],
        "e_receita": e_receita,
        "parcelas": parcelas,
        "periodicidade_recorrencia": periodicidade,
        "debito_automatico": debito_automatico,
        "possivel_transferencia": bool(op.get('possivel_transferencia')),
        "conta_origem_nome": op.get('conta_origem_nome'),
        "conta_destino_nome": op.get('conta_destino_nome'),
        "fonte_operacional": op.get('fonte_operacional'),
        "confianca_operacional": op.get('confianca_operacional', 0.0),
        "convergencia_categoria": sugestao_categoria['convergencia_categoria'],
        "evidencias_categoria": sugestao_categoria['evidencias_categoria'],
        "convergencia_operacional": op.get('convergencia_operacional', 0.0),
        "evidencias_operacionais": op.get('evidencias_operacionais', 0),
        "confianca": score_final,
        **meta,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Rotas
# ─────────────────────────────────────────────────────────────────────────────
@bp.route("/lancar-texto", methods=["GET", "POST"])
@login_required
def lancar_texto():
    uid = int(current_user.id)
    if request.method == "POST":
        shared_text = (request.form.get("text") or request.form.get("title") or request.form.get("url") or "").strip()
    else:
        shared_text = (request.args.get("texto") or "").strip()

    wants_pwa = str((request.args.get("pwa") or request.form.get("pwa") or "")).strip().lower() in {"1", "true", "yes", "sim"}
    if wants_pwa:
        params = {"aba": "assistente", "modo": "lancar", "legacy": "lancar-texto"}
        if shared_text:
            params["texto"] = shared_text
        return redirect(url_for('lancamentos.lancar_rapido', **params))

    with get_db_connection() as conn:
        ensure_defensive_schema_compatibility(conn)
        historico = [dict(r) for r in conn.execute(
            """SELECT l.id, l.descricao, l.valor, l.data_competencia,
                      c.nome AS cat_nome, l.meio_pagamento
               FROM lancamentos l
               LEFT JOIN categorias c ON c.id = l.id_categoria
               WHERE l.usuario_id=?
               ORDER BY l.id DESC LIMIT 10""",
            (uid,)
        ).fetchall()]
        for h in historico:
            h["valor"] = _centavos_to_reais(h.get("valor"), 0.0)

        categorias = [dict(c) for c in _fetch_categorias_visiveis(conn, uid)]

        contas = [dict(c) for c in conn.execute("SELECT id, nome FROM contas WHERE usuario_id=?", (uid,)).fetchall()]
        cartoes = [dict(c) for c in conn.execute("SELECT id, nome FROM cartoes WHERE usuario_id=?", (uid,)).fetchall()]

    return render_template("lancar_texto.html", historico=historico, categorias=categorias, contas=contas, cartoes=cartoes, app_version=APP_VERSION, shared_text=shared_text)


@bp.route("/api/lancar-texto/analisar", methods=["POST"])
@login_required
def api_analisar():
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    texto = (data.get("texto") or "").strip()

    if not texto: return jsonify({"erro": "Texto vazio."}), 400

    with get_db_connection() as conn:
        ensure_defensive_schema_compatibility(conn)
        resultado = _parse_linguagem_natural(texto, conn, uid)

    return jsonify(resultado)


@bp.route("/api/lancar-texto/salvar", methods=["POST"])
@login_required
def api_salvar():
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}

    descricao = (data.get("descricao") or "").strip()
    valor_raw = data.get("valor")
    data_comp = _safe_ymd(data.get("data") or date.today().isoformat())
    id_categoria = data.get("id_categoria")
    id_subcategoria = data.get("id_subcategoria")
    meio_pagamento = normalizar_meio_pagamento(data.get("meio_pagamento") or "")
    parcelas = max(1, int(data.get("parcelas") or 1))
    periodicidade_recorrencia = (data.get("periodicidade_recorrencia") or "").strip().lower()
    debito_automatico = 1 if data.get("debito_automatico") else 0
    ai_feedback = data.get("ai_feedback") if isinstance(data.get("ai_feedback"), dict) else None

    if not descricao: return jsonify({"erro": "Descrição obrigatória."}), 400
    try: valor = _parse_valor_salvar(valor_raw)
    except (ValueError, TypeError): return jsonify({"erro": "Valor inválido."}), 400
    if valor == 0: return jsonify({"erro": "Valor não pode ser zero."}), 400

    with get_db_connection() as conn:
        ensure_defensive_schema_compatibility(conn)
        feedback_operacional = None
        try:
            feedback_operacional = sugerir_contexto_operacional(conn, uid, descricao, abs(int(valor or 0)), meio_atual=meio_pagamento)
        except Exception as _e_feedback_oper:
            _log.debug('[lancar_texto] sugestao operacional salvar: %s', _e_feedback_oper)
        id_cat, sub_id = _validar_categoria_subcategoria(conn, uid, str(id_categoria) if id_categoria else None, str(id_subcategoria) if id_subcategoria else None)
        
        # 🐛 BUGFIX: Garante que o sinal bate com o tipo da categoria no banco, evitando relatórios corrompidos
        valor_norm = _normalizar_valor_por_categoria(conn, id_cat, valor)

        if parcelas == 1:
            duplicado = conn.execute(
                """SELECT id FROM lancamentos
                   WHERE usuario_id = ? AND valor = ? AND COALESCE(meio_pagamento,'') = ?
                     AND COALESCE(data_competencia,'') = ?
                     AND LOWER(TRIM(COALESCE(descricao,''))) = LOWER(TRIM(?))
                   ORDER BY id DESC LIMIT 1""",
                (uid, int(valor_norm), meio_pagamento or "", data_comp or "", descricao),
            ).fetchone()
            if duplicado:
                return jsonify({"erro": "Possível duplicidade detectada. Revise o lançamento já existente antes de criar outro igual.", "duplicate_id": int(duplicado["id"])}), 409
        
        is_cartao = meio_pagamento.startswith("cartao_")
        estado_realizado = "NAO" if is_cartao else "SIM"
        data_pg = None if is_cartao else data_comp
        ultimo_lanc_id = None

        if parcelas > 1 and is_cartao:
            import uuid
            grupo = f"PARC-{uuid.uuid4().hex[:10].upper()}"
            total_abs = abs(valor_norm)
            sinal = -1 if valor_norm < 0 else 1
            base = total_abs // parcelas
            resto = total_abs % parcelas

            for i in range(1, parcelas + 1):
                dt = _add_months(data_comp, i - 1)
                desc_parcela = f"{descricao} ({i}/{parcelas})"
                valor_parcela = sinal * int(base + resto if i == parcelas else base)

                ultimo_lanc_id = _inserir_lancamento(
                    conn, uid, valor_parcela, desc_parcela, None, int(id_cat) if id_cat else None, sub_id,
                    meio_pagamento, dt, None, None, "NAO", 0, grupo_parcelas=grupo, parcela_atual=i, parcelas_total=parcelas
                )
            mensagem = f"'{descricao}' salvo em {parcelas}x com sucesso!"
        else:
            ultimo_lanc_id = _inserir_lancamento(
                conn, uid, valor_norm, descricao, None, int(id_cat) if id_cat else None, sub_id,
                meio_pagamento, data_comp, None, data_pg, estado_realizado, 0,
            )
            mensagem = f"'{descricao}' salvo com sucesso!"

        rec_id = None
        if ultimo_lanc_id and periodicidade_recorrencia in {"mensal", "semanal", "anual"} and parcelas == 1:
            dia_venc, dia_semana, mes_vencimento = dia_referencia_para_recorrencia(data_comp, periodicidade_recorrencia)
            rec_id = criar_recorrencia(
                conn,
                uid,
                descricao=descricao,
                valor_centavos=valor_norm,
                id_categoria=int(id_cat) if id_cat else None,
                id_subcategoria=sub_id,
                meio_pagamento=meio_pagamento,
                dia_vencimento=dia_venc,
                frequencia=periodicidade_recorrencia,
                debito_automatico=debito_automatico,
                dia_semana=dia_semana,
                mes_vencimento=mes_vencimento,
            )
            conn.execute(
                "UPDATE lancamentos SET recorrente=1, periodicidade=? WHERE id=? AND usuario_id=?",
                (periodicidade_recorrencia, ultimo_lanc_id, uid),
            )
            if debito_automatico and not is_cartao:
                conn.execute(
                    "UPDATE lancamentos SET tags=TRIM(COALESCE(tags,'') || CASE WHEN COALESCE(tags,'')='' THEN 'débito automático' ELSE ', débito automático' END, ', ') WHERE id=? AND usuario_id=?",
                    (ultimo_lanc_id, uid),
                )
            mensagem += " Automação recorrente ativada."

        if int(id_cat or 0):
            try:
                registrar_feedback_categorizacao(
                    conn, uid, descricao, meio_pagamento, int(id_cat), sub_id,
                    id_categoria_sugerida=ai_feedback.get("id_categoria_sugerida") if ai_feedback else None,
                    id_subcategoria_sugerida=ai_feedback.get("id_subcategoria_sugerida") if ai_feedback else None,
                    fonte_sugestao=str((ai_feedback or {}).get("fonte_sugestao") or "lancar_texto"),
                    confianca_sugestao=(ai_feedback or {}).get("confianca_sugestao"),
                    canal="lancar_texto",
                )
            except Exception as _e_feedback:
                _log.warning("[lancar_texto] feedback: %s", _e_feedback)
        try:
            registrar_feedback_operacional(
                conn, uid, descricao,
                meio_aplicado=meio_pagamento,
                periodicidade_aplicada=periodicidade_recorrencia,
                debito_automatico_aplicado=bool(debito_automatico),
                transferencia_aplicada=False,
                sugestao=feedback_operacional,
                canal='lancar_texto',
            )
        except Exception as _e_feedback_oper:
            _log.debug('[lancar_texto] feedback operacional: %s', _e_feedback_oper)

        session["undo_last_action"] = {
            "action": "create_lancamentos",
            "label": "Inclusão concluída. Você pode desfazer esta criação.",
            "payload": {"ids": [int(ultimo_lanc_id)] if ultimo_lanc_id else []},
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        session.modified = True
        registrar_auditoria(conn, uid, "lancamento_texto_criado", "lancamentos", int(ultimo_lanc_id) if ultimo_lanc_id else None, descricao[:120], request=request)
        conn.commit()

    return jsonify({"ok": True, "mensagem": mensagem, "lancamento_id": ultimo_lanc_id, "recorrente_id": rec_id})


@bp.route("/api/lancar-texto/historico")
@login_required
def api_historico():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        ensure_defensive_schema_compatibility(conn)
        rows = [dict(r) for r in conn.execute(
            """SELECT l.id, l.descricao, l.valor, l.data_competencia, c.nome AS cat_nome
               FROM lancamentos l
               LEFT JOIN categorias c ON c.id = l.id_categoria
               WHERE l.usuario_id=?
               ORDER BY l.id DESC LIMIT 20""",
            (uid,)
        ).fetchall()]
        for r in rows:
            r["valor"] = _centavos_to_reais(r.get("valor"), 0.0)
    return jsonify(rows)