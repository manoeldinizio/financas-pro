"""
blueprints/lancar_texto.py — Lançamento por Linguagem Natural (v25)
Inspirado no GranAI: "Comprei 40 reais de pão e leite no débito hoje"
→ extrai valor, categoria, meio de pagamento, data e salva automaticamente.
"""
from __future__ import annotations

import re
import json
from datetime import datetime, date, timedelta
from typing import Optional, Dict, Any

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection
from services import _centavos_to_reais, _safe_ymd
from common import _inserir_lancamento, _validar_categoria_subcategoria
from settings import APP_VERSION

bp = Blueprint("lancar_texto", __name__)


# ─────────────────────────────────────────────────────────────────────────────
# Mapa de palavras-chave para categorias (português BR)
# ─────────────────────────────────────────────────────────────────────────────
CATEGORIA_PALAVRAS: Dict[str, list] = {
    "Alimentação": [
        "pão", "leite", "mercado", "supermercado", "padaria", "açougue", "feira",
        "restaurante", "lanche", "pizza", "hamburguer", "ifood", "uber eats",
        "rappi", "comida", "alimento", "café", "churrasco", "marmita",
        "hortifruti", "verdura", "fruta", "carne", "frango", "peixe",
        "sorvete", "doce", "salgado", "bebida", "refrigerante", "suco",
        "jantar", "almoço", "café da manhã",
    ],
    "Transporte": [
        "uber", "99", "táxi", "gasolina", "combustível", "posto",
        "ônibus", "metro", "trem", "passagem", "bilhete", "estacionamento",
        "pedágio", "multa", "ipva", "seguro auto", "revisão carro",
        "oficina", "mecânico", "pneu", "óleo",
    ],
    "Saúde": [
        "farmácia", "remédio", "medicamento", "médico", "consulta", "dentista",
        "exame", "hospital", "plano de saúde", "academia", "gym", "fisio",
        "psicólogo", "psicóloga", "terapia", "óculos", "ótica",
    ],
    "Educação": [
        "escola", "faculdade", "universidade", "curso", "livro", "apostila",
        "material escolar", "mensalidade", "concurso", "cursinho",
        "aula", "professor", "tutoria", "inglês", "idioma",
    ],
    "Casa": [
        "aluguel", "condomínio", "iptu", "água", "luz", "energia",
        "gás", "internet", "tv a cabo", "streaming", "reforma",
        "material de construção", "faxina", "faxineira", "diarista",
        "mobília", "móvel", "eletrodoméstico",
    ],
    "Lazer": [
        "cinema", "teatro", "show", "ingresso", "viagem", "hotel",
        "pousada", "airbnb", "passeio", "parque", "clube", "game",
        "playstation", "netflix", "spotify", "amazon prime", "disney",
        "hobby", "artesanato",
    ],
    "Vestuário": [
        "roupa", "calçado", "tênis", "camisa", "calça", "sapato",
        "bolsa", "acessório", "moda", "loja", "shopping",
    ],
    "Receita": [
        "salário", "pagamento", "freela", "freelance", "venda",
        "recebimento", "rendimento", "transferência recebida",
        "pix recebido", "depósito",
    ],
}

# Sinônimos de meios de pagamento
MEIOS_SINONIMOS: Dict[str, list] = {
    "debito": ["débito", "debito", "débito", "cartão de débito", "no débito"],
    "credito": ["crédito", "credito", "cartão", "cartão de crédito", "no crédito", "parcel"],
    "pix": ["pix", "transferência", "transferencia", "ted", "doc"],
    "dinheiro": ["dinheiro", "espécie", "especie", "cash"],
}

# Padrões de data em linguagem natural
DATA_PALAVRAS: Dict[str, str] = {
    "hoje": "today",
    "ontem": "yesterday",
    "anteontem": "day_before_yesterday",
}


# ─────────────────────────────────────────────────────────────────────────────
# Parser de linguagem natural
# ─────────────────────────────────────────────────────────────────────────────

def _extrair_valor(texto: str) -> Optional[int]:
    """Extrai valor monetário do texto, retorna centavos."""
    padroes = [
        r'r\$\s*(\d+(?:[.,]\d{1,2})?)',        # R$ 40,00
        r'(\d+(?:[.,]\d{1,2})?)\s*reais?',      # 40 reais
        r'(\d+(?:[.,]\d{1,2})?)\s*r\$',         # 40 R$
        r'\b(\d+(?:[.,]\d{1,2})?)\b',            # apenas número (último recurso)
    ]
    texto_lower = texto.lower()
    for padrao in padroes:
        m = re.search(padrao, texto_lower)
        if m:
            s = m.group(1).replace(".", "").replace(",", ".")
            try:
                return int(round(float(s) * 100))
            except ValueError:
                continue
    return None


def _extrair_data(texto: str) -> str:
    """Extrai data do texto. Retorna formato YYYY-MM-DD."""
    hoje = date.today()
    texto_lower = texto.lower()

    if "hoje" in texto_lower:
        return hoje.isoformat()
    if "ontem" in texto_lower:
        return (hoje - timedelta(days=1)).isoformat()
    if "anteontem" in texto_lower:
        return (hoje - timedelta(days=2)).isoformat()

    # DD/MM ou DD/MM/AAAA
    m = re.search(r'\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b', texto)
    if m:
        d = int(m.group(1))
        mo = int(m.group(2))
        y = int(m.group(3)) if m.group(3) else hoje.year
        if y < 100:
            y += 2000
        try:
            return date(y, mo, d).isoformat()
        except ValueError:
            pass

    # Nome do mês
    meses = {
        "janeiro": 1, "fevereiro": 2, "março": 3, "abril": 4,
        "maio": 5, "junho": 6, "julho": 7, "agosto": 8,
        "setembro": 9, "outubro": 10, "novembro": 11, "dezembro": 12,
    }
    for nome_mes, num_mes in meses.items():
        m = re.search(rf'\b(\d{{1,2}})\s+(?:de\s+)?{nome_mes}\b', texto_lower)
        if m:
            d = int(m.group(1))
            try:
                return date(hoje.year, num_mes, d).isoformat()
            except ValueError:
                pass

    return hoje.isoformat()


def _extrair_categoria_id(texto: str, conn, uid: int) -> Optional[int]:
    """Tenta identificar a categoria pelo texto. Retorna o id ou None."""
    texto_lower = texto.lower()

    # 1) Tenta via regras cadastradas pelo usuário
    regras = conn.execute(
        """SELECT padrao, operador, id_categoria, campo FROM regras_categorizacao
           WHERE usuario_id=? AND ativo=1 ORDER BY prioridade""",
        (uid,)
    ).fetchall()
    for regra in regras:
        try:
            padrao = str(regra["padrao"])
            op = str(regra["operador"])
            campo_valor = texto_lower
            if op == "contains" and padrao.lower() in campo_valor:
                return int(regra["id_categoria"]) if regra["id_categoria"] else None
            elif op == "startswith" and campo_valor.startswith(padrao.lower()):
                return int(regra["id_categoria"]) if regra["id_categoria"] else None
            elif op == "regex" and re.search(padrao, campo_valor, re.IGNORECASE):
                return int(regra["id_categoria"]) if regra["id_categoria"] else None
        except Exception:
            continue

    # 2) Mapa interno de palavras-chave
    cat_scores: Dict[str, int] = {}
    for cat_nome, palavras in CATEGORIA_PALAVRAS.items():
        score = sum(1 for p in palavras if p.lower() in texto_lower)
        if score > 0:
            cat_scores[cat_nome] = score

    if not cat_scores:
        return None

    melhor_cat = max(cat_scores, key=lambda k: cat_scores[k])

    # Busca id no banco
    row = conn.execute(
        "SELECT id FROM categorias WHERE LOWER(nome)=LOWER(?) AND (usuario_id=? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 LIMIT 1",
        (melhor_cat, uid)
    ).fetchone()
    if row:
        return int(row["id"])

    # Tenta match parcial
    row = conn.execute(
        "SELECT id FROM categorias WHERE LOWER(nome) LIKE LOWER(?) AND (usuario_id=? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 LIMIT 1",
        (f"%{melhor_cat}%", uid)
    ).fetchone()
    return int(row["id"]) if row else None


def _extrair_meio_pagamento(texto: str, conn, uid: int) -> str:
    """Identifica o meio de pagamento. Tenta vincular a uma conta/cartão real."""
    texto_lower = texto.lower()

    # Detecta cartão de crédito primeiro (mais específico)
    if any(p in texto_lower for p in MEIOS_SINONIMOS["credito"]):
        cartao = conn.execute(
            "SELECT id FROM cartoes WHERE usuario_id=? LIMIT 1", (uid,)
        ).fetchone()
        if cartao:
            return f"cartao_{cartao['id']}"

    # PIX / transferência
    if any(p in texto_lower for p in MEIOS_SINONIMOS["pix"]):
        conta = conn.execute(
            "SELECT id FROM contas WHERE usuario_id=? LIMIT 1", (uid,)
        ).fetchone()
        if conta:
            return f"conta_{conta['id']}"

    # Débito
    if any(p in texto_lower for p in MEIOS_SINONIMOS["debito"]):
        conta = conn.execute(
            "SELECT id FROM contas WHERE usuario_id=? LIMIT 1", (uid,)
        ).fetchone()
        if conta:
            return f"conta_{conta['id']}"

    # Padrão: primeira conta disponível
    conta = conn.execute(
        "SELECT id FROM contas WHERE usuario_id=? LIMIT 1", (uid,)
    ).fetchone()
    if conta:
        return f"conta_{conta['id']}"

    return "dinheiro"


def _extrair_descricao_limpa(texto: str) -> str:
    """Remove padrões de valor e data para criar uma descrição limpa."""
    limpo = texto

    # Remove valores monetários
    limpo = re.sub(r'r\$\s*\d+(?:[.,]\d{1,2})?', '', limpo, flags=re.IGNORECASE)
    limpo = re.sub(r'\d+(?:[.,]\d{1,2})?\s*reais?', '', limpo, flags=re.IGNORECASE)

    # Remove datas
    limpo = re.sub(r'\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b', '', limpo)

    # Remove palavras de tempo
    for palavra in ["hoje", "ontem", "anteontem"]:
        limpo = re.sub(rf'\b{palavra}\b', '', limpo, flags=re.IGNORECASE)

    # Remove meios de pagamento comuns
    for sinonimos in MEIOS_SINONIMOS.values():
        for s in sinonimos:
            limpo = re.sub(rf'\b{re.escape(s)}\b', '', limpo, flags=re.IGNORECASE)

    # Remove conectores
    limpo = re.sub(r'\b(comprei|gastei|paguei|no|na|de|do|da|com|em|a|o)\b', '', limpo, flags=re.IGNORECASE)

    # Limpa espaços extras
    limpo = " ".join(limpo.split())
    return limpo.strip() or texto.strip()


def _parse_linguagem_natural(texto: str, conn, uid: int) -> Dict[str, Any]:
    """Extrai todos os campos do texto em linguagem natural."""
    valor = _extrair_valor(texto)
    data = _extrair_data(texto)
    cat_id = _extrair_categoria_id(texto, conn, uid)
    meio = _extrair_meio_pagamento(texto, conn, uid)
    descricao = _extrair_descricao_limpa(texto)

    # Detecta se é receita ou despesa
    receita_palavras = CATEGORIA_PALAVRAS.get("Receita", [])
    e_receita = any(p.lower() in texto.lower() for p in receita_palavras)

    # Sinal: despesa = negativo, receita = positivo
    if valor and not e_receita:
        valor = -abs(valor)
    elif valor and e_receita:
        valor = abs(valor)

    # Busca nome da categoria
    cat_nome = None
    if cat_id:
        row = conn.execute("SELECT nome FROM categorias WHERE id=?", (cat_id,)).fetchone()
        cat_nome = row["nome"] if row else None

    # Busca nome do meio
    meio_nome = meio
    if meio.startswith("conta_"):
        try:
            cid = int(meio.split("_")[1])
            row = conn.execute("SELECT nome FROM contas WHERE id=?", (cid,)).fetchone()
            meio_nome = f"Conta: {row['nome']}" if row else meio
        except Exception:
            pass
    elif meio.startswith("cartao_"):
        try:
            cid = int(meio.split("_")[1])
            row = conn.execute("SELECT nome FROM cartoes WHERE id=?", (cid,)).fetchone()
            meio_nome = f"Cartão: {row['nome']}" if row else meio
        except Exception:
            pass

    return {
        "valor": valor,
        "valor_reais": _centavos_to_reais(valor, 0.0) if valor else None,
        "data": data,
        "id_categoria": cat_id,
        "cat_nome": cat_nome,
        "meio_pagamento": meio,
        "meio_nome": meio_nome,
        "descricao": descricao or texto[:100],
        "e_receita": e_receita,
        "confianca": _calcular_confianca(valor, cat_id, meio),
    }


def _calcular_confianca(valor, cat_id, meio) -> int:
    """Calcula score de confiança de 0 a 100."""
    score = 0
    if valor:
        score += 40
    if cat_id:
        score += 35
    if meio and meio != "dinheiro":
        score += 25
    return score


# ─────────────────────────────────────────────────────────────────────────────
# Rotas
# ─────────────────────────────────────────────────────────────────────────────
@bp.route("/lancar-texto", methods=["GET"])
@login_required
def lancar_texto():
    uid = int(current_user.id)
    with get_db_connection() as conn:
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

        # Categorias para o formulário de confirmação
        categorias = [dict(c) for c in conn.execute(
            "SELECT id, nome, tipo FROM categorias WHERE (usuario_id=? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 ORDER BY tipo, nome",
            (uid,)
        ).fetchall()]

        contas = [dict(c) for c in conn.execute(
            "SELECT id, nome FROM contas WHERE usuario_id=?", (uid,)
        ).fetchall()]

        cartoes = [dict(c) for c in conn.execute(
            "SELECT id, nome FROM cartoes WHERE usuario_id=?", (uid,)
        ).fetchall()]

    return render_template(
        "lancar_texto.html",
        historico=historico,
        categorias=categorias,
        contas=contas,
        cartoes=cartoes,
        app_version=APP_VERSION,
    )


@bp.route("/api/lancar-texto/analisar", methods=["POST"])
@login_required
def api_analisar():
    """Analisa o texto e retorna os campos extraídos (preview antes de salvar)."""
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    texto = (data.get("texto") or "").strip()

    if not texto:
        return jsonify({"erro": "Texto vazio."}), 400

    with get_db_connection() as conn:
        resultado = _parse_linguagem_natural(texto, conn, uid)

    return jsonify(resultado)


@bp.route("/api/lancar-texto/salvar", methods=["POST"])
@login_required
def api_salvar():
    """Salva o lançamento após confirmação/correção do usuário."""
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}

    descricao = (data.get("descricao") or "").strip()
    valor_raw = data.get("valor")
    data_comp = _safe_ymd(data.get("data") or date.today().isoformat())
    id_categoria = data.get("id_categoria")
    meio_pagamento = data.get("meio_pagamento") or ""

    if not descricao:
        return jsonify({"erro": "Descrição obrigatória."}), 400

    try:
        valor = int(valor_raw) if valor_raw is not None else 0
    except (ValueError, TypeError):
        return jsonify({"erro": "Valor inválido."}), 400

    if valor == 0:
        return jsonify({"erro": "Valor não pode ser zero."}), 400

    with get_db_connection() as conn:
        id_cat, sub_id = _validar_categoria_subcategoria(
            conn, uid,
            str(id_categoria) if id_categoria else None,
            None
        )

        _inserir_lancamento(
            conn, uid,
            valor, descricao, None,
            int(id_cat) if id_cat else None, sub_id,
            meio_pagamento, data_comp,
            None, None, "SIM", 0,
        )
        conn.commit()

    return jsonify({"ok": True, "mensagem": f"'{descricao}' salvo com sucesso!"})


@bp.route("/api/lancar-texto/historico")
@login_required
def api_historico():
    uid = int(current_user.id)
    with get_db_connection() as conn:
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
