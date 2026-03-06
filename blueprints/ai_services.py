from __future__ import annotations

import json
import os
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

try:
    import requests  # type: ignore
except Exception:  # pragma: no cover
    requests = None  # type: ignore

from common import _visao_where
from services import _centavos_to_reais, _score_saude_financeira, _add_months
from services_v21_additions import burn_rate_info
from constants import ConfiguracoesPadrao


# ─────────────────────────────────────────────────────────────────────────────
# Snapshot financeiro (contexto para a IA)
# ─────────────────────────────────────────────────────────────────────────────

def build_ai_snapshot(conn, uid: int, mes: str, cfg: dict, casa_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Monta um snapshot (preferencialmente agregado) para o Assistente.
    O objetivo é responder perguntas com contexto sem vazar dados demais.
    """
    date_expr = "COALESCE(data_pagamento, data_competencia)"
    where_visao, params_visao, modo_casa_eff, casa_id_eff = _visao_where(conn, uid)
    casa_id_use = casa_id_eff if casa_id is None else casa_id

    receitas = _centavos_to_reais(
        conn.execute(
            f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos "
            f"WHERE {where_visao} AND strftime('%Y-%m', {date_expr}) = ? AND valor > 0",
            (*params_visao, mes),
        ).fetchone()["total"],
        0.0,
    )
    despesas = abs(_centavos_to_reais(
        conn.execute(
            f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos "
            f"WHERE {where_visao} AND strftime('%Y-%m', {date_expr}) = ? AND valor < 0",
            (*params_visao, mes),
        ).fetchone()["total"],
        0.0,
    ))
    saldo = round(receitas - despesas, 2)
    taxa_poupanca = round(((receitas - despesas) / receitas * 100.0), 1) if receitas > 0 else 0.0

    contas = conn.execute("SELECT COALESCE(saldo_atual,0) AS s FROM contas WHERE usuario_id = ?", (uid,)).fetchall()
    disponivel = round(sum(_centavos_to_reais(r["s"], 0.0) for r in contas), 2)

    investido = 0.0
    try:
        last_snap = conn.execute(
            "SELECT total_fixa, total_variavel FROM patrimonio_snapshots WHERE usuario_id = ? ORDER BY ano_mes DESC LIMIT 1",
            (uid,),
        ).fetchone()
        if last_snap:
            investido_cent = int(last_snap["total_fixa"] or 0) + int(last_snap["total_variavel"] or 0)
            investido = round(_centavos_to_reais(investido_cent, 0.0), 2)
        else:
            row_inv = conn.execute(
                "SELECT COALESCE(SUM(valor),0) AS total FROM patrimonio WHERE usuario_id = ? AND classe_investimento IN ('Fixa','Variável')",
                (uid,),
            ).fetchone()
            investido = round(_centavos_to_reais(row_inv["total"], 0.0), 2)
    except Exception:
        investido = 0.0

    hoje = date.today()
    m1 = (hoje.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    m2 = _add_months(m1 + "-01", -1)[:7]
    m3 = _add_months(m1 + "-01", -2)[:7]
    rows = conn.execute(
        f"SELECT strftime('%Y-%m', {date_expr}) AS ym, COALESCE(SUM(valor),0) AS total "
        f"FROM lancamentos WHERE {where_visao} AND valor < 0 AND COALESCE(realizado,'SIM') = 'SIM' "
        f"AND strftime('%Y-%m', {date_expr}) IN (?, ?, ?) GROUP BY ym",
        (*params_visao, m1, m2, m3),
    ).fetchall()
    media = sum(abs(_centavos_to_reais(r["total"], 0.0)) for r in rows) / 3.0 if rows else 0.0
    reserva_alvo = round(media * int(cfg.get("reserva_meses", 6)), 2)
    reserva_atual = _centavos_to_reais(
        conn.execute(
            "SELECT COALESCE(SUM(COALESCE(acumulado,0)),0) AS total FROM patrimonio "
            "WHERE usuario_id = ? AND (lower(tipo) IN ('reserva','projeto') OR lower(descricao) LIKE '%reserva%')",
            (uid,),
        ).fetchone()["total"],
        0.0,
    )
    reserva_gap = round(max(0.0, reserva_alvo - reserva_atual), 2)

    total_orc_desp = _centavos_to_reais(
        conn.execute(
            "SELECT COALESCE(SUM(o.valor),0) AS total FROM orcamentos o "
            "JOIN categorias c ON c.id = o.id_categoria "
            "WHERE o.usuario_id = ? AND o.ano_mes = ? AND c.tipo = 'Despesa'",
            (uid, mes),
        ).fetchone()["total"],
        0.0,
    )
    incluir_pendentes = bool(int(cfg.get("incluir_pendentes_orcamento", 1)) == 1)
    filtro_real = "" if incluir_pendentes else " AND COALESCE(realizado,'SIM') = 'SIM' "

    where_casa = ""
    params_casa: List[Any] = []
    if casa_id_use:
        where_casa = " AND (casa_id = ? OR compartilhada = 1)"
        params_casa = [str(casa_id_use)]

    total_real_desp = abs(_centavos_to_reais(
        conn.execute(
            f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos "
            f"WHERE {where_visao} AND strftime('%Y-%m', {date_expr}) = ? AND valor < 0{filtro_real}{where_casa}",
            (*params_visao, mes, *params_casa),
        ).fetchone()["total"],
        0.0,
    ))
    orc_pct = round((total_real_desp / total_orc_desp * 100.0), 1) if total_orc_desp > 0 else 0.0

    br = burn_rate_info(conn, uid, mes, casa_id_use)
    restante_orc = 0.0
    for c in br.get("categorias", []):
        try:
            restante_orc += max(0, (int(c.get("orc_centavos") or 0) - int(c.get("real_centavos") or 0))) / 100.0
        except Exception:
            pass
    restante_orc = round(restante_orc, 2)

    saude = _score_saude_financeira(receitas, despesas, reserva_atual, reserva_alvo, metas_ativas=0)

    # Contas e cartões disponíveis (para contexto de ações)
    lista_contas = [dict(r) for r in conn.execute(
        "SELECT id, nome FROM contas WHERE usuario_id=? ORDER BY nome", (uid,)
    ).fetchall()]
    lista_cartoes = [dict(r) for r in conn.execute(
        "SELECT id, nome FROM cartoes WHERE usuario_id=? ORDER BY nome", (uid,)
    ).fetchall()]
    lista_categorias = [dict(r) for r in conn.execute(
        "SELECT id, nome, tipo FROM categorias WHERE (usuario_id=? OR usuario_id IS NULL) AND ativo=1 ORDER BY nome",
        (uid,)
    ).fetchall()]

    snap: Dict[str, Any] = {
        "mes": mes,
        "kpis": {
            "receitas_mes": round(receitas, 2),
            "despesas_mes": round(despesas, 2),
            "saldo_mes": saldo,
            "taxa_poupanca_pct": taxa_poupanca,
            "disponivel": disponivel,
            "investido": investido,
            "reserva_atual": round(reserva_atual, 2),
            "reserva_alvo": reserva_alvo,
            "reserva_gap": reserva_gap,
            "orcamento_total_despesas": round(total_orc_desp, 2),
            "orcamento_realizado_despesas": round(total_real_desp, 2),
            "orcamento_pct": orc_pct,
            "orcamento_restante": restante_orc,
        },
        "saude_financeira": saude,
        "burn_rate": {
            "dias_restantes": br.get("dias_restantes"),
            "top_categorias_pct": [
                {"nome": c.get("nome"), "pct": c.get("pct"), "status": c.get("status")}
                for c in (br.get("categorias") or [])[:6]
            ],
        },
        "contas_disponiveis": lista_contas,
        "cartoes_disponiveis": lista_cartoes,
        "categorias_disponiveis": lista_categorias[:30],
    }

    scope = (cfg.get("ai_scope") or "aggregates").strip().lower()
    if scope in ("transactions_last_30", "transactions_last_90"):
        dias = 30 if scope == "transactions_last_30" else 90
        desde = (date.today() - timedelta(days=dias)).strftime("%Y-%m-%d")
        where_visao_l, params_visao_l, _, _ = _visao_where(conn, uid, alias="l")
        rows_tx = conn.execute(
            f"SELECT l.data_competencia, l.descricao, l.valor, c.nome AS categoria "
            f"FROM lancamentos l LEFT JOIN categorias c ON l.id_categoria = c.id "
            f"WHERE {where_visao_l} AND date(COALESCE(l.data_pagamento, l.data_competencia)) >= date(?) "
            f"ORDER BY date(COALESCE(l.data_pagamento, l.data_competencia)) DESC LIMIT 60",
            (*params_visao_l, desde),
        ).fetchall()
        snap["transacoes_recentes"] = [
            {
                "data": (r["data_competencia"] or "")[:10],
                "descricao": (r["descricao"] or "")[:120],
                "valor": round(_centavos_to_reais(r["valor"], 0.0), 2),
                "categoria": (r["categoria"] or "Sem categoria")[:60],
            }
            for r in rows_tx
        ]

    return snap


# ─────────────────────────────────────────────────────────────────────────────
# SISTEMA DE AÇÕES (IA Agêntica) — v35
# ─────────────────────────────────────────────────────────────────────────────

_RE_VALOR = re.compile(r"R?\$?\s*([\d]{1,3}(?:[.,\d]*))", re.IGNORECASE)
_RE_DIA   = re.compile(r"\b(\d{1,2})\b")

def _extrair_valor_reais(texto: str) -> Optional[float]:
    """Extrai o primeiro valor monetário encontrado no texto."""
    for m in _RE_VALOR.finditer(texto):
        raw = m.group(1).replace(".", "").replace(",", ".")
        try:
            return float(raw)
        except Exception:
            pass
    return None


def _detectar_intencao(texto: str, snapshot: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Detecta se o usuário quer executar uma ação no sistema.
    Retorna dict com {acao, params} ou None se for apenas consulta.
    v35: Suporte a criar conta, cartão, lançamento, meta, orçamento, categoria, recorrente.
    """
    t = texto.lower().strip()

    # ── CRIAR CONTA ──────────────────────────────────────────────────────────
    if re.search(r"(criar|adicionar|cadastrar|nova?)\s+conta", t):
        valor = _extrair_valor_reais(texto) or 0.0
        nome_match = re.search(r"conta\s+(?:corrente|poupança|poupanca|investimento|digital)?\s*(?:no?|na|do?|da|em)?\s*([A-Za-zÀ-ú\s]{2,30})", texto, re.IGNORECASE)
        nome = nome_match.group(1).strip() if nome_match else "Nova Conta"
        # Detectar tipo
        tipo = "corrente"
        if re.search(r"poupan[çc]a", t): tipo = "poupança"
        elif re.search(r"investimento", t): tipo = "investimento"
        elif re.search(r"digital", t): tipo = "digital"
        return {"acao": "criar_conta", "params": {"nome": nome, "tipo": tipo, "saldo_inicial": valor}}

    # ── CRIAR CARTÃO ─────────────────────────────────────────────────────────
    if re.search(r"(criar|adicionar|cadastrar|novo?)\s+cart[aã]o", t):
        valor = _extrair_valor_reais(texto) or 0.0
        nome_match = re.search(r"cart[aã]o\s+(?:de\s+cr[eé]dito\s+)?(?:do?|da|no?|na|em)?\s*([A-Za-zÀ-ú\s]{2,30})", texto, re.IGNORECASE)
        nome = nome_match.group(1).strip().title() if nome_match else "Novo Cartão"
        fech_m = re.search(r"fechamento\s+(?:dia\s+)?(\d{1,2})", t)
        venc_m  = re.search(r"vencimento\s+(?:dia\s+)?(\d{1,2})", t)
        dia_fech = int(fech_m.group(1)) if fech_m else 5
        dia_venc = int(venc_m.group(1)) if venc_m else 12
        contas = snapshot.get("contas_disponiveis", [])
        id_conta = contas[0]["id"] if contas else None
        return {"acao": "criar_cartao", "params": {
            "nome": nome, "limite": valor, "dia_fechamento": dia_fech,
            "dia_vencimento": dia_venc, "id_conta": id_conta
        }}

    # ── CRIAR LANÇAMENTO ─────────────────────────────────────────────────────
    if re.search(r"(lançar|registrar|adicionar|anotar|paguei|recebi|gastei)\s", t):
        valor = _extrair_valor_reais(texto)
        if valor:
            eh_despesa = bool(re.search(r"(paguei|gastei|despesa|comprei|lancei|registre?\s+despesa)", t))
            eh_receita = bool(re.search(r"(recebi|salário|renda|receita|entrou)", t))
            sinal = -1 if (eh_despesa or not eh_receita) else 1
            # Tentar extrair descrição
            desc_m = re.search(r"(?:lançar?|registrar?|paguei|recebi|gastei)\s+(?:R?\$?\s*[\d.,]+\s+(?:reais?\s+)?)?(?:de?\s+|no?\s+|na?\s+|para\s+|com\s+)?(.{3,50})", texto, re.IGNORECASE)
            descricao = desc_m.group(1).strip() if desc_m else texto[:60]
            descricao = re.sub(r"\s+(hoje|ontem|amanhã)\s*$", "", descricao, flags=re.IGNORECASE).strip()
            # Data
            data = date.today().isoformat()
            if re.search(r"\bontem\b", t):
                data = (date.today() - timedelta(days=1)).isoformat()
            return {"acao": "criar_lancamento", "params": {
                "valor_reais": round(valor * sinal, 2),
                "descricao": descricao,
                "data": data,
            }}

    # ── CRIAR META ───────────────────────────────────────────────────────────
    if re.search(r"(criar|adicionar|nova?)\s+meta", t):
        valor = _extrair_valor_reais(texto) or 0.0
        nome_m = re.search(r"meta\s+(?:de\s+)?(?:para\s+)?([A-Za-zÀ-ú\s]{2,40})", texto, re.IGNORECASE)
        nome = nome_m.group(1).strip() if nome_m else "Nova Meta"
        prazo_m = re.search(r"(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4})", texto)
        prazo = prazo_m.group(1) if prazo_m else None
        return {"acao": "criar_meta", "params": {"nome": nome, "valor_alvo": valor, "data_prazo": prazo}}

    # ── CRIAR ORÇAMENTO ──────────────────────────────────────────────────────
    if re.search(r"(criar|definir|ajustar|setar|configurar)\s+or[çc]amento", t):
        valor = _extrair_valor_reais(texto) or 0.0
        cat_m = re.search(r"or[çc]amento\s+(?:de\s+)?(?:para\s+)?(?:R?\$?\s*[\d.,]+\s+(?:reais?\s+)?para\s+)?([A-Za-zÀ-ú\s]{2,40})", texto, re.IGNORECASE)
        cat_nome = cat_m.group(1).strip() if cat_m else ""
        categorias = snapshot.get("categorias_disponiveis", [])
        id_cat = None
        for c in categorias:
            if cat_nome.lower() in c["nome"].lower() or c["nome"].lower() in cat_nome.lower():
                id_cat = c["id"]
                break
        mes = datetime.now().strftime("%Y-%m")
        return {"acao": "criar_orcamento", "params": {"valor": valor, "id_categoria": id_cat, "cat_nome": cat_nome, "ano_mes": mes}}

    # ── CRIAR CATEGORIA ──────────────────────────────────────────────────────
    if re.search(r"(criar|adicionar|nova?)\s+categoria", t):
        nome_m = re.search(r"categoria\s+(?:de\s+)?(?:para\s+)?(?:chamada?\s+|nome\s+)?([A-Za-zÀ-ú\s]{2,40})", texto, re.IGNORECASE)
        nome = nome_m.group(1).strip() if nome_m else "Nova Categoria"
        tipo = "Despesa"
        if re.search(r"receita", t): tipo = "Receita"
        return {"acao": "criar_categoria", "params": {"nome": nome, "tipo": tipo}}

    return None


def executar_acao_ia(intencao: Dict[str, Any], conn, uid: int) -> Dict[str, Any]:
    """
    Executa a ação detectada pela IA no banco de dados.
    Retorna {ok: bool, mensagem: str, dados: dict}.
    v35: criar_conta, criar_cartao, criar_lancamento, criar_meta, criar_orcamento, criar_categoria.
    """
    acao = intencao.get("acao")
    params = intencao.get("params", {})

    try:
        if acao == "criar_conta":
            nome = (params.get("nome") or "Nova Conta")[:60].strip()
            saldo_cent = int(round(float(params.get("saldo_inicial") or 0) * 100))
            conn.execute(
                "INSERT INTO contas (nome, saldo_inicial, saldo_atual, usuario_id) VALUES (?,?,?,?)",
                (nome, saldo_cent, saldo_cent, uid)
            )
            conn.commit()
            return {"ok": True, "mensagem": f"✅ Conta <b>{nome}</b> criada com saldo inicial de {_fmt_brl(saldo_cent/100)}.", "dados": {"nome": nome}}

        elif acao == "criar_cartao":
            nome = (params.get("nome") or "Novo Cartão")[:60].strip()
            limite_cent = int(round(float(params.get("limite") or 0) * 100))
            dia_fech = max(1, min(int(params.get("dia_fechamento") or 5), 31))
            dia_venc  = max(1, min(int(params.get("dia_vencimento") or 12), 31))
            id_conta = params.get("id_conta")
            if not id_conta:
                c = conn.execute("SELECT id FROM contas WHERE usuario_id=? LIMIT 1", (uid,)).fetchone()
                if not c:
                    return {"ok": False, "mensagem": "⚠️ Você precisa criar uma conta bancária antes de adicionar um cartão."}
                id_conta = c["id"]
            conn.execute(
                "INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id) VALUES (?,?,?,?,?,?)",
                (nome, limite_cent, dia_fech, dia_venc, id_conta, uid)
            )
            conn.commit()
            return {"ok": True, "mensagem": (
                f"✅ Cartão <b>{nome}</b> criado!<br>"
                f"Limite: {_fmt_brl(limite_cent/100)} | Fechamento: dia {dia_fech} | Vencimento: dia {dia_venc}"
            ), "dados": {"nome": nome}}

        elif acao == "criar_lancamento":
            valor_reais = float(params.get("valor_reais") or 0)
            valor_cent = int(round(valor_reais * 100))
            descricao = (params.get("descricao") or "Lançamento via IA")[:200].strip()
            data_comp = params.get("data") or date.today().isoformat()
            realizado = "SIM"
            conn.execute(
                "INSERT INTO lancamentos (valor, descricao, data_competencia, meio_pagamento, usuario_id, realizado) VALUES (?,?,?,?,?,?)",
                (valor_cent, descricao, data_comp, "dinheiro", uid, realizado)
            )
            conn.commit()
            tipo = "📥 Receita" if valor_cent > 0 else "📤 Despesa"
            return {"ok": True, "mensagem": (
                f"✅ Lançamento registrado!<br>"
                f"{tipo}: <b>{_fmt_brl(abs(valor_reais))}</b><br>"
                f"Descrição: {descricao}<br>Data: {data_comp}"
            ), "dados": {"valor": valor_reais, "descricao": descricao}}

        elif acao == "criar_meta":
            nome = (params.get("nome") or "Nova Meta")[:100].strip()
            valor_cent = int(round(float(params.get("valor_alvo") or 0) * 100))
            prazo = params.get("data_prazo")
            conn.execute(
                "INSERT INTO metas (usuario_id, nome, valor_alvo, valor_atual, data_prazo, ativa) VALUES (?,?,?,0,?,1)",
                (uid, nome, valor_cent, prazo)
            )
            conn.commit()
            return {"ok": True, "mensagem": (
                f"✅ Meta <b>{nome}</b> criada!<br>"
                f"Valor alvo: {_fmt_brl(valor_cent/100)}"
                + (f"<br>Prazo: {prazo}" if prazo else "")
            ), "dados": {"nome": nome}}

        elif acao == "criar_orcamento":
            valor_cent = int(round(float(params.get("valor") or 0) * 100))
            id_cat = params.get("id_categoria")
            cat_nome = params.get("cat_nome") or "Geral"
            ano_mes = params.get("ano_mes") or datetime.now().strftime("%Y-%m")
            if not id_cat:
                return {"ok": False, "mensagem": f"⚠️ Categoria '<b>{cat_nome}</b>' não encontrada. Verifique o nome ou crie a categoria primeiro."}
            conn.execute(
                "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, valor) VALUES (?,?,?,?) "
                "ON CONFLICT(usuario_id, ano_mes, id_categoria, id_subcategoria) DO UPDATE SET valor=excluded.valor",
                (uid, ano_mes, id_cat, valor_cent)
            )
            conn.commit()
            return {"ok": True, "mensagem": f"✅ Orçamento de <b>{_fmt_brl(valor_cent/100)}</b> definido para <b>{cat_nome}</b> em {ano_mes}.", "dados": {}}

        elif acao == "criar_categoria":
            nome = (params.get("nome") or "Nova Categoria")[:80].strip()
            tipo = params.get("tipo") or "Despesa"
            if tipo not in ("Receita", "Despesa"):
                tipo = "Despesa"
            existente = conn.execute(
                "SELECT id FROM categorias WHERE LOWER(nome)=? AND usuario_id=?",
                (nome.lower(), uid)
            ).fetchone()
            if existente:
                return {"ok": False, "mensagem": f"⚠️ Categoria <b>{nome}</b> já existe."}
            conn.execute(
                "INSERT INTO categorias (nome, tipo, usuario_id, ativo) VALUES (?,?,?,1)",
                (nome, tipo, uid)
            )
            conn.commit()
            return {"ok": True, "mensagem": f"✅ Categoria <b>{nome}</b> ({tipo}) criada com sucesso!", "dados": {}}

    except Exception as e:
        import logging
        logging.getLogger(__name__).error("[IA Ação] %s: %s", acao, e)
        return {"ok": False, "mensagem": f"❌ Erro ao executar ação '{acao}': {e}"}

    return {"ok": False, "mensagem": "Ação não reconhecida."}


# ─────────────────────────────────────────────────────────────────────────────
# Resposta principal do Assistente (com suporte a ações)
# ─────────────────────────────────────────────────────────────────────────────

def gerar_resposta_assistente(pergunta: str, snapshot: Dict[str, Any], cfg: dict,
                               conn=None, uid: int = 0) -> Dict[str, Any]:
    """
    Decide se usa provedor externo ou resposta local.
    v35: suporte a ações (conn + uid obrigatórios para execução de ações).
    Retorna dict {resposta: str, acao_executada: bool, resultado_acao: dict|None}.
    """
    # 1. Detectar intenção de ação
    if conn is not None and uid:
        intencao = _detectar_intencao(pergunta, snapshot)
        if intencao:
            resultado = executar_acao_ia(intencao, conn, uid)
            return {
                "resposta": resultado["mensagem"],
                "acao_executada": resultado["ok"],
                "resultado_acao": resultado,
            }

    # 2. Resposta informativa (LLM ou local)
    habil = bool(int(cfg.get("ai_habilitada", 0)) == 1)
    provider = (cfg.get("ai_provider") or "off").strip().lower()
    model = (cfg.get("ai_model") or "").strip()
    if not habil or provider == "off":
        resposta = _resposta_local(pergunta, snapshot)
    elif provider == "local":
        resposta = _resposta_local(pergunta, snapshot)
    elif provider == "openai":
        key = os.getenv("OPENAI_API_KEY", "").strip()
        if not key:
            resposta = "⚠️ O Assistente está ligado, mas falta a variável de ambiente OPENAI_API_KEY no servidor."
        else:
            resposta = _resposta_openai(pergunta, snapshot, key, model=model)
    elif provider == "gemini":
        key = os.getenv("GEMINI_API_KEY", "").strip()
        if not key:
            resposta = "⚠️ O Assistente está ligado, mas falta a variável de ambiente GEMINI_API_KEY no servidor."
        else:
            resposta = _resposta_gemini(pergunta, snapshot, key, model=model)
    elif provider == "anthropic":
        key = os.getenv("ANTHROPIC_API_KEY", "").strip()
        if not key:
            resposta = "⚠️ O Assistente está ligado, mas falta a variável de ambiente ANTHROPIC_API_KEY no servidor."
        else:
            resposta = _resposta_claude(pergunta, snapshot, key, model=model)
    else:
        resposta = _resposta_local(pergunta, snapshot)

    return {"resposta": resposta, "acao_executada": False, "resultado_acao": None}


# ─────────────────────────────────────────────────────────────────────────────
# Respostas locais (sem LLM)
# ─────────────────────────────────────────────────────────────────────────────

def _resposta_local(pergunta: str, snapshot: Dict[str, Any]) -> str:
    p = (pergunta or "").lower()
    k = snapshot.get("kpis", {}) or {}
    saude = snapshot.get("saude_financeira", {}) or {}

    linhas = []
    linhas.append("Aqui vai um resumo do seu mês (baseado nos dados do sistema):")
    linhas.append(f"• Receitas: {_fmt_brl(k.get('receitas_mes', 0))}")
    linhas.append(f"• Despesas: {_fmt_brl(k.get('despesas_mes', 0))}")
    linhas.append(f"• Saldo: {_fmt_brl(k.get('saldo_mes', 0))} (poupança: {k.get('taxa_poupanca_pct', 0)}%)")
    linhas.append(f"• Disponível (contas): {_fmt_brl(k.get('disponivel', 0))} | Investido: {_fmt_brl(k.get('investido', 0))}")
    linhas.append(f"• Reserva: {_fmt_brl(k.get('reserva_atual', 0))} de {_fmt_brl(k.get('reserva_alvo', 0))} (gap: {_fmt_brl(k.get('reserva_gap', 0))})")
    if k.get("orcamento_total_despesas", 0) > 0:
        linhas.append(f"• Orçamento (despesas): {k.get('orcamento_pct', 0)}% usado — restante {_fmt_brl(k.get('orcamento_restante', 0))}")

    if saude:
        linhas.append(f"• Saúde financeira: {saude.get('nivel', '—')} ({saude.get('score', '—')}/100)")

    dicas = []
    if k.get("saldo_mes", 0) < 0:
        dicas.append("Você está no negativo no mês — priorize cortar gastos variáveis e revisar assinaturas.")
    if k.get("reserva_gap", 0) > 0:
        dicas.append("Sua reserva ainda não bateu o alvo — tente automatizar um aporte mensal.")
    if k.get("orcamento_pct", 0) >= 90:
        dicas.append("Orçamento quase estourando — revise categorias com maior % no termômetro de gasto.")
    if not dicas and saude.get("score", 0) >= 70:
        dicas.append("Seu mês parece equilibrado — mantenha a disciplina e revise metas trimestralmente.")

    if "cabe" in p or "posso comprar" in p or "consigo comprar" in p:
        dicas.insert(0, 'Para uma resposta objetiva de compra, use o simulador "Cabe no bolso?" (ele considera orçamento, recorrentes e reserva).')

    # Dica sobre ações disponíveis
    dicas.append("💡 <b>Dica:</b> Você também pode me pedir para criar contas, cartões, lançamentos, metas e orçamentos diretamente por aqui!")

    out = "<br>".join(linhas)
    if dicas:
        out += "<hr class='my-2' style='border-color:var(--ab-border);'>"
        out += "<b>Sugestões rápidas</b><br>" + "<br>".join("• " + d for d in dicas[:5])

    return out


# ─────────────────────────────────────────────────────────────────────────────
# LLMs (opcionais) — mantendo compatibilidade com v34
# ─────────────────────────────────────────────────────────────────────────────

_SYSTEM_PROMPT_BASE = (
    "Você é um assistente financeiro pessoal integrado ao app FinançasPro. "
    "Responda em português do Brasil, de forma objetiva e personalizada. "
    "Use APENAS os dados do snapshot fornecido — nunca invente números. "
    "Se faltar informação, diga onde ver no sistema. "
    "IMPORTANTE: Você também pode CRIAR dados no sistema quando o usuário pedir. "
    "Ações disponíveis que o usuário pode solicitar:\n"
    "- Criar conta: 'criar conta corrente no Bradesco com saldo R$500'\n"
    "- Criar cartão: 'adicionar cartão Nubank com limite R$3000 fechamento dia 3 vencimento dia 10'\n"
    "- Criar lançamento: 'registrar gasto de R$50 de almoço hoje'\n"
    "- Criar meta: 'criar meta Viagem Paris R$10000'\n"
    "- Criar orçamento: 'definir orçamento de R$800 para Alimentação'\n"
    "- Criar categoria: 'adicionar categoria Pets (Despesa)'\n"
    "Para ações, o sistema as processará automaticamente — você só precisa confirmar ou informar."
)


def _resposta_openai(pergunta: str, snapshot: Dict[str, Any], api_key: str, model: str = "") -> str:
    """Chama a API OpenAI. BUG-A02 FIX v34: retry 1x após 429."""
    import time
    if requests is None:
        return "⚠️ Biblioteca 'requests' não está disponível no ambiente."
    m = model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions")
    payload = {
        "model": m,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT_BASE},
            {"role": "user", "content": "SNAPSHOT_JSON:\n" + json.dumps(snapshot, ensure_ascii=False)},
            {"role": "user", "content": "PERGUNTA:\n" + pergunta},
        ],
        "temperature": 0.2,
        "max_tokens": 500,
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    def _fazer_chamada():
        return requests.post(url, headers=headers, json=payload, timeout=20)

    try:
        r = _fazer_chamada()
        if r.status_code == 429:
            time.sleep(3)
            r = _fazer_chamada()
        if r.status_code == 429:
            return _resposta_local(pergunta, snapshot) + (
                "<hr class='my-2'><small class='text-muted'>⚠️ Limite OpenAI atingido — resumo local.</small>"
            )
        if r.status_code >= 400:
            return f"⚠️ Erro no provedor OpenAI (HTTP {r.status_code}). Verifique a chave e o modelo."
        data = r.json()
        return (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip() or _resposta_local(pergunta, snapshot)
    except Exception:
        return _resposta_local(pergunta, snapshot)


def _resposta_gemini(pergunta: str, snapshot: Dict[str, Any], api_key: str, model: str = "") -> str:
    """Chama a API Gemini. FIX-429 v36: retry exponencial (3s→8s→20s) + fallback inteligente."""
    import time
    import logging as _logging
    _log_ai = _logging.getLogger(__name__)

    if requests is None:
        return "⚠️ Biblioteca 'requests' não está disponível no ambiente."

    # FIX BUG-G01/G03: modelo padrão e substituição de obsoletos
    _modelos_obsoletos = {"gemini-1.5-flash", "gemini-1.5-flash-latest", "gemini-1.5-pro", "gemini-pro"}
    m = model or os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
    if m in _modelos_obsoletos:
        m = "gemini-2.0-flash"

    # FIX-429 v36: lista de fallback de modelos (tenta o próximo se 429 persistir)
    _modelo_fallback = "gemini-2.0-flash-lite"
    url_base = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?key={key}"

    prompt = (
        _SYSTEM_PROMPT_BASE + "\n\n"
        "SNAPSHOT_JSON:\n" + json.dumps(snapshot, ensure_ascii=False) +
        "\n\nPERGUNTA:\n" + pergunta
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 500},
    }

    # FIX-429 v36: retry exponencial com backoff — usa constantes centralizadas (constants.py)
    _RETRY_DELAYS = ConfiguracoesPadrao.GEMINI_RETRY_DELAYS

    def _chamar_modelo(nome_modelo: str):
        _url = url_base.format(modelo=nome_modelo, key=api_key)
        return requests.post(_url, json=payload, timeout=25)

    def _executar_com_retry(nome_modelo: str):
        """Tenta até 3 vezes com backoff exponencial antes de desistir."""
        for tentativa, delay in enumerate(_RETRY_DELAYS, 1):
            try:
                r = _chamar_modelo(nome_modelo)
                if r.status_code == 429:
                    _log_ai.warning(
                        "[Gemini] 429 Too Many Requests (modelo=%s, tentativa=%d/%d). "
                        "Aguardando %ds antes de tentar novamente...",
                        nome_modelo, tentativa, len(_RETRY_DELAYS), delay
                    )
                    if tentativa < len(_RETRY_DELAYS):
                        time.sleep(delay)
                        continue
                    return None  # Esgotou tentativas
                return r
            except Exception as _exc:
                _log_ai.warning("[Gemini] Exceção na tentativa %d: %s", tentativa, _exc)
                if tentativa < len(_RETRY_DELAYS):
                    time.sleep(delay)
        return None

    try:
        # Primeira tentativa com modelo principal
        r = _executar_com_retry(m)

        # FIX-429 v36: se esgotou retries no modelo principal, tenta modelo lite como fallback
        if r is None and m != _modelo_fallback:
            _log_ai.warning("[Gemini] Limite persistente no modelo '%s'. Tentando fallback '%s'.", m, _modelo_fallback)
            r = _executar_com_retry(_modelo_fallback)

        # Se ainda None, usa resposta local enriquecida
        if r is None:
            _log_ai.error("[Gemini] Todos os modelos atingiram o limite de requisições (429). Usando resumo local.")
            return _resposta_local(pergunta, snapshot) + (
                "<hr class='my-2'><small class='text-muted'>"
                "⚠️ Limite da API Gemini atingido — exibindo resumo local. "
                "Aguarde alguns minutos e tente novamente.</small>"
            )

        if r.status_code == 404:
            return (
                f"⚠️ Modelo Gemini '<b>{m}</b>' não encontrado (HTTP 404). "
                "Acesse <b>Configurações → IA</b> e altere o modelo para "
                "<code>gemini-2.0-flash</code>."
            )
        if r.status_code in (401, 403):
            return f"⚠️ Chave da API Gemini inválida (HTTP {r.status_code}). Verifique GEMINI_API_KEY."
        if r.status_code >= 400:
            _log_ai.error("[Gemini] Erro HTTP %d na resposta.", r.status_code)
            return f"⚠️ Erro no provedor Gemini (HTTP {r.status_code})."

        data = r.json()
        # FIX-429 v36: checar se a resposta tem promptFeedback com SAFETY block
        if data.get("promptFeedback", {}).get("blockReason"):
            _log_ai.warning("[Gemini] Prompt bloqueado por safety: %s", data["promptFeedback"])
            return _resposta_local(pergunta, snapshot)

        cand = (data.get("candidates") or [{}])[0]
        # Checar finishReason para detectar recusa
        finish_reason = cand.get("finishReason", "")
        if finish_reason in ("SAFETY", "RECITATION", "OTHER"):
            _log_ai.warning("[Gemini] Resposta recusada (finishReason=%s).", finish_reason)
            return _resposta_local(pergunta, snapshot)

        parts = ((cand.get("content") or {}).get("parts") or [])
        text = " ".join((p.get("text") or "") for p in parts).strip()
        return text or _resposta_local(pergunta, snapshot)

    except Exception as _exc:
        _log_ai.error("[Gemini] Exceção inesperada: %s", _exc)
        return _resposta_local(pergunta, snapshot)


def _fmt_brl(v: Any) -> str:
    try:
        f = float(v or 0)
    except Exception:
        f = 0.0
    s = f"{f:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {s}"


def _resposta_claude(pergunta: str, snapshot: Dict[str, Any], api_key: str, model: str = "") -> str:
    """Chama a API da Anthropic (Claude). BUG-A03 FIX v34: modelo padrão correto. FIX MODEL-001 v37: atualizado para claude-haiku-4-5."""
    # FIX CODE-005: usa o 'requests' já importado no topo do módulo (era importado novamente aqui)
    m = model or os.getenv("CLAUDE_MODEL", "claude-haiku-4-5-20251001")
    url = "https://api.anthropic.com/v1/messages"
    user_content = (
        f"SNAPSHOT_JSON:\n{json.dumps(snapshot, ensure_ascii=False)}\n\n"
        f"PERGUNTA: {pergunta}"
    )
    try:
        r = requests.post(url, json={
            "model": m,
            "max_tokens": 1024,
            "system": _SYSTEM_PROMPT_BASE,
            "messages": [{"role": "user", "content": user_content}],
        }, headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }, timeout=30)
        if r.status_code != 200:
            return f"⚠️ Erro no provedor Claude (HTTP {r.status_code}). Verifique ANTHROPIC_API_KEY."
        data = r.json()
        return (data.get("content") or [{}])[0].get("text", "").strip() or _resposta_local(pergunta, snapshot)
    except Exception:
        return _resposta_local(pergunta, snapshot)
