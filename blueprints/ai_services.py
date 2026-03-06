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

    # IA-004: últimas 10 transações sempre disponíveis no contexto da IA
    where_visao_ctx, params_visao_ctx, _, _ = _visao_where(conn, uid, alias="l")
    rows_ult = conn.execute(
        f"SELECT l.data_competencia, l.descricao, l.valor, c.nome AS categoria "
        f"FROM lancamentos l LEFT JOIN categorias c ON l.id_categoria = c.id "
        f"WHERE {where_visao_ctx} "
        f"ORDER BY date(COALESCE(l.data_pagamento, l.data_competencia)) DESC LIMIT 10",
        params_visao_ctx,
    ).fetchall()
    snap["ultimas_transacoes"] = [
        {
            "data": (r["data_competencia"] or "")[:10],
            "descricao": (r["descricao"] or "")[:80],
            "valor": round(_centavos_to_reais(r["valor"], 0.0), 2),
            "categoria": (r["categoria"] or "Sem categoria")[:60],
        }
        for r in rows_ult
    ]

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

# IA-003: valores por extenso (pt-BR)
_VALORES_EXTENSO: Dict[str, float] = {
    "um": 1, "dois": 2, "tres": 3, "três": 3, "quatro": 4, "cinco": 5,
    "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10,
    "vinte": 20, "trinta": 30, "quarenta": 40, "cinquenta": 50,
    "sessenta": 60, "setenta": 70, "oitenta": 80, "noventa": 90,
    "cem": 100, "cento": 100, "duzentos": 200, "duzentas": 200,
    "trezentos": 300, "quatrocentos": 400, "quinhentos": 500,
    "seiscentos": 600, "setecentos": 700, "oitocentos": 800, "novecentos": 900,
    "mil": 1000,
}

def _extrair_valor_reais(texto: str) -> Optional[float]:
    """Extrai o primeiro valor monetário encontrado no texto.
    IA-003: suporta valores por extenso (cinquenta, cem, etc.)."""
    for m in _RE_VALOR.finditer(texto):
        raw = m.group(1).replace(".", "").replace(",", ".")
        try:
            return float(raw)
        except Exception:
            pass
    # Tentar por extenso (ex: "cinquenta reais", "cem conto")
    t = texto.lower()
    for palavra, valor in sorted(_VALORES_EXTENSO.items(), key=lambda x: -x[1]):
        if re.search(r"\b" + palavra + r"\b", t):
            return float(valor)
    return None


def _detectar_intencao(texto: str, snapshot: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Detecta se o usuário quer executar uma ação no sistema.
    Retorna dict com {acao, params} ou None se for apenas consulta.
    v42: editar_lancamento, excluir_lancamento (confirmação), criar_recorrente, marcar_pago.
    """
    t = texto.lower().strip()

    # ── CONFIRMAR EXCLUSÃO ────────────────────────────────────────────────────
    if re.search(r"\bconfirm[ao]\b|\bsim\b|\bpode\s+excluir\b|\bpode\s+apagar\b", t):
        if snapshot.get("_pendente_exclusao"):
            return {"acao": "confirmar_exclusao", "params": snapshot["_pendente_exclusao"]}

    # ── EXCLUIR LANÇAMENTO ────────────────────────────────────────────────────
    if re.search(r"(excluir|apagar|deletar|remover|cancela[r]?)\s.*(lançamento|gasto|despesa|receita)", t):
        desc_m = re.search(r"(?:excluir|apagar|deletar|remover|cancelar)\s+(?:o\s+|a\s+)?(?:lançamento\s+(?:de\s+)?)?(.{3,60})", texto, re.IGNORECASE)
        descricao_hint = desc_m.group(1).strip() if desc_m else ""
        return {"acao": "excluir_lancamento", "params": {"descricao_hint": descricao_hint}}

    # ── EDITAR LANÇAMENTO ────────────────────────────────────────────────────
    if re.search(r"(editar|alterar|corrigir|mudar|atualizar)\s.*(lançamento|gasto|despesa|valor|descrição)", t):
        valor = _extrair_valor_reais(texto)
        desc_m = re.search(r"(?:editar|alterar|corrigir|mudar|atualizar)\s+(?:o\s+|a\s+)?(?:lançamento\s+)?(.{3,60})", texto, re.IGNORECASE)
        descricao_hint = desc_m.group(1).strip() if desc_m else ""
        return {"acao": "editar_lancamento", "params": {
            "descricao_hint": descricao_hint,
            "novo_valor": valor,
        }}

    # ── MARCAR COMO PAGO ────────────────────────────────────────────────────
    if re.search(r"(marcar?\s+(?:como\s+)?pag[oa]|paguei\s+a\s+conta|efetivar|realizei?\s+o\s+pagamento)", t):
        desc_m = re.search(r"(?:marcar?|paguei|efetivar)\s+(?:como\s+pago\s+)?(?:a\s+)?(.{3,60})", texto, re.IGNORECASE)
        descricao_hint = desc_m.group(1).strip() if desc_m else ""
        return {"acao": "marcar_pago", "params": {"descricao_hint": descricao_hint}}

    # ── CRIAR RECORRENTE ─────────────────────────────────────────────────────
    if re.search(r"(recorrente|todo\s+m[eê]s|mensalmente|todo\s+dia|todo\s+ano|anualmente|toda\s+semana|semanalmente)", t):
        valor = _extrair_valor_reais(texto)
        if valor:
            eh_despesa = bool(re.search(r"(pago|pagar|despesa|gasto|conta|aluguel|mensalidade)", t))
            sinal = -1 if eh_despesa else 1
            desc_m = re.search(r"(?:recorrente\s+de\s+|todo\s+m[eê]s\s+)?(?:R?\$?\s*[\d.,]+\s+(?:reais?\s+)?)?(?:de\s+|para\s+)?(.{3,50})", texto, re.IGNORECASE)
            descricao = desc_m.group(1).strip() if desc_m else texto[:60]
            dia_m = re.search(r"\b(?:dia\s+)?(\d{1,2})\b", t)
            dia = int(dia_m.group(1)) if dia_m and 1 <= int(dia_m.group(1)) <= 31 else 1
            periodicidade = "mensal"
            if re.search(r"semanal|toda\s+semana", t): periodicidade = "semanal"
            elif re.search(r"anual|todo\s+ano", t): periodicidade = "anual"
            return {"acao": "criar_recorrente", "params": {
                "valor_reais": round(valor * sinal, 2),
                "descricao": descricao,
                "dia": dia,
                "periodicidade": periodicidade,
            }}

    # ── CRIAR CONTA ──────────────────────────────────────────────────────────
    if re.search(r"(criar|adicionar|cadastrar|nova?)\s+conta", t):
        valor = _extrair_valor_reais(texto) or 0.0
        nome_match = re.search(r"conta\s+(?:corrente|poupança|poupanca|investimento|digital)?\s*(?:no?|na|do?|da|em)?\s*([A-Za-zÀ-ú\s]{2,30})", texto, re.IGNORECASE)
        nome = nome_match.group(1).strip() if nome_match else "Nova Conta"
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
    if re.search(r"(lançar|registrar|adicionar|anotar|paguei|recebi|gastei|comprei)\s", t):
        valor = _extrair_valor_reais(texto)
        if valor:
            eh_despesa = bool(re.search(r"(paguei|gastei|despesa|comprei|lancei|registre?\s+despesa)", t))
            eh_receita = bool(re.search(r"(recebi|salário|renda|receita|entrou)", t))
            sinal = -1 if (eh_despesa or not eh_receita) else 1
            desc_m = re.search(r"(?:lançar?|registrar?|paguei|recebi|gastei|comprei)\s+(?:R?\$?\s*[\d.,]+\s+(?:reais?\s+)?)?(?:de?\s+|no?\s+|na?\s+|para\s+|com\s+)?(.{3,50})", texto, re.IGNORECASE)
            descricao = desc_m.group(1).strip() if desc_m else texto[:60]
            descricao = re.sub(r"\s+(hoje|ontem|amanhã)\s*$", "", descricao, flags=re.IGNORECASE).strip()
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
    v42: editar_lancamento, excluir_lancamento (com confirmação), criar_recorrente, marcar_pago.
    """
    acao = intencao.get("acao")
    params = intencao.get("params", {})

    try:
        if acao == "excluir_lancamento":
            hint = (params.get("descricao_hint") or "").strip()
            rows = conn.execute(
                "SELECT id, descricao, valor, data_competencia FROM lancamentos "
                "WHERE usuario_id=? AND descricao LIKE ? ORDER BY data_competencia DESC LIMIT 3",
                (uid, f"%{hint[:40]}%")
            ).fetchall()
            if not rows:
                return {"ok": False, "mensagem": f"⚠️ Nenhum lançamento encontrado com '{hint}'. Verifique o nome e tente novamente."}
            r = rows[0]
            tipo = "📤 Despesa" if r["valor"] < 0 else "📥 Receita"
            return {
                "ok": True,
                "mensagem": (
                    f"⚠️ <b>Confirmar exclusão?</b><br><br>"
                    f"{tipo}: <b>{r['descricao']}</b> — {_fmt_brl(abs(r['valor'])/100)}<br>"
                    f"Data: {r['data_competencia']}<br><br>"
                    f"👉 Responda <b>confirmar exclusão</b> para deletar permanentemente ou <b>cancelar</b> para desistir."
                ),
                "dados": {"_pendente_exclusao": {"id": r["id"], "descricao": r["descricao"]}},
                "requer_confirmacao": True,
            }

        elif acao == "confirmar_exclusao":
            id_lanc = params.get("id")
            desc = params.get("descricao", "lançamento")
            if not id_lanc:
                return {"ok": False, "mensagem": "⚠️ Nenhuma exclusão pendente encontrada."}
            conn.execute("DELETE FROM lancamentos WHERE id=? AND usuario_id=?", (id_lanc, uid))
            conn.commit()
            return {"ok": True, "mensagem": f"✅ Lançamento <b>{desc}</b> excluído com sucesso.", "dados": {}}

        elif acao == "editar_lancamento":
            hint = (params.get("descricao_hint") or "").strip()
            novo_valor = params.get("novo_valor")
            rows = conn.execute(
                "SELECT id, descricao, valor, data_competencia FROM lancamentos "
                "WHERE usuario_id=? AND descricao LIKE ? ORDER BY data_competencia DESC LIMIT 1",
                (uid, f"%{hint[:40]}%")
            ).fetchall()
            if not rows:
                return {"ok": False, "mensagem": f"⚠️ Nenhum lançamento encontrado com '{hint}'."}
            r = rows[0]
            if novo_valor is not None:
                sinal = -1 if r["valor"] < 0 else 1
                novo_cent = int(round(abs(float(novo_valor)) * 100 * sinal))
                conn.execute("UPDATE lancamentos SET valor=? WHERE id=? AND usuario_id=?", (novo_cent, r["id"], uid))
                conn.commit()
                return {"ok": True, "mensagem": (
                    f"✅ Lançamento <b>{r['descricao']}</b> atualizado!<br>"
                    f"Valor: {_fmt_brl(abs(r['valor'])/100)} → <b>{_fmt_brl(abs(novo_valor))}</b>"
                ), "dados": {}}
            return {"ok": False, "mensagem": "⚠️ Informe o novo valor. Ex: 'alterar almoço para R$45'"}

        elif acao == "marcar_pago":
            hint = (params.get("descricao_hint") or "").strip()
            rows = conn.execute(
                "SELECT id, descricao, valor FROM lancamentos "
                "WHERE usuario_id=? AND COALESCE(realizado,'SIM')='NAO' AND descricao LIKE ? "
                "ORDER BY vencimento ASC LIMIT 1",
                (uid, f"%{hint[:40]}%")
            ).fetchall()
            if not rows:
                rows = conn.execute(
                    "SELECT id, descricao, valor FROM lancamentos "
                    "WHERE usuario_id=? AND COALESCE(realizado,'SIM')='NAO' ORDER BY vencimento ASC LIMIT 1",
                    (uid,)
                ).fetchall()
            if not rows:
                return {"ok": False, "mensagem": "⚠️ Nenhum lançamento pendente encontrado."}
            r = rows[0]
            conn.execute(
                "UPDATE lancamentos SET realizado='SIM', data_pagamento=? WHERE id=? AND usuario_id=?",
                (date.today().isoformat(), r["id"], uid)
            )
            conn.commit()
            return {"ok": True, "mensagem": (
                f"✅ <b>{r['descricao']}</b> marcado como pago!<br>"
                f"Valor: {_fmt_brl(abs(r['valor'])/100)}"
            ), "dados": {}}

        elif acao == "criar_recorrente":
            valor_reais = float(params.get("valor_reais") or 0)
            valor_cent = int(round(valor_reais * 100))
            descricao = (params.get("descricao") or "Lançamento Recorrente")[:200].strip()
            dia = max(1, min(int(params.get("dia") or 1), 31))
            periodicidade = params.get("periodicidade") or "mensal"
            # Inserir na tabela de recorrentes (ou em lancamentos com flag)
            conn.execute(
                "INSERT INTO lancamentos (valor, descricao, data_competencia, meio_pagamento, usuario_id, realizado, recorrente, periodicidade) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (valor_cent, descricao, date.today().replace(day=min(dia, 28)).isoformat(), "dinheiro", uid, "NAO", 1, periodicidade)
            )
            conn.commit()
            tipo = "📥 Receita" if valor_cent > 0 else "📤 Despesa"
            return {"ok": True, "mensagem": (
                f"✅ Lançamento recorrente criado!<br>"
                f"{tipo}: <b>{_fmt_brl(abs(valor_reais))}</b> — {descricao}<br>"
                f"Periodicidade: {periodicidade} · Dia: {dia}"
            ), "dados": {}}

        elif acao == "criar_conta":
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


def _detectar_intencao_llm(pergunta: str, snapshot: Dict[str, Any], provider: str,
                            api_key: str, model: str) -> Optional[Dict[str, Any]]:
    """
    IA-002: usa o próprio LLM para classificar intenção via JSON mode.
    Mais robusto que regex para variações do português.
    Retorna dict {acao, params} ou None.
    """
    if requests is None:
        return None
    import logging as _log
    _intent_prompt = (
        "Analise a mensagem do usuário e retorne APENAS um objeto JSON válido, sem markdown.\n"
        "Se for uma AÇÃO, retorne: {\"acao\": \"<tipo>\", \"params\": {...}}\n"
        "Se for uma CONSULTA/PERGUNTA, retorne: {\"acao\": null}\n\n"
        "Tipos de ação:\n"
        "- criar_lancamento: {\"valor_reais\": float (negativo=despesa), \"descricao\": str, \"data\": \"YYYY-MM-DD\"}\n"
        "- criar_recorrente: {\"valor_reais\": float, \"descricao\": str, \"dia\": int, \"periodicidade\": \"mensal|semanal|anual\"}\n"
        "- criar_meta: {\"nome\": str, \"valor_alvo\": float, \"data_prazo\": str|null}\n"
        "- criar_orcamento: {\"valor\": float, \"cat_nome\": str, \"ano_mes\": \"YYYY-MM\"}\n"
        "- criar_conta: {\"nome\": str, \"tipo\": str, \"saldo_inicial\": float}\n"
        "- criar_cartao: {\"nome\": str, \"limite\": float, \"dia_fechamento\": int, \"dia_vencimento\": int}\n"
        "- criar_categoria: {\"nome\": str, \"tipo\": \"Despesa|Receita\"}\n"
        "- marcar_pago: {\"descricao_hint\": str}\n"
        "- excluir_lancamento: {\"descricao_hint\": str}\n"
        "- editar_lancamento: {\"descricao_hint\": str, \"novo_valor\": float|null}\n\n"
        f"Hoje: {date.today().isoformat()}\n"
        "Responda SOMENTE com o JSON, sem nenhum texto adicional."
    )
    user_msg = f"Mensagem: {pergunta}"
    try:
        if provider == "openai":
            url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions")
            r = requests.post(url, headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": model or "gpt-4o-mini", "messages": [
                    {"role": "system", "content": _intent_prompt},
                    {"role": "user", "content": user_msg}
                ], "temperature": 0, "max_tokens": 200, "response_format": {"type": "json_object"}},
                timeout=10)
            if r.status_code == 200:
                raw = (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
                data = json.loads(raw or "{}")
                return data if data.get("acao") else None
        elif provider == "anthropic":
            url = "https://api.anthropic.com/v1/messages"
            r = requests.post(url, headers={"x-api-key": api_key, "anthropic-version": "2023-06-01",
                "content-type": "application/json"},
                json={"model": model or "claude-haiku-4-5-20251001", "max_tokens": 200,
                    "system": _intent_prompt, "messages": [{"role": "user", "content": user_msg}]},
                timeout=10)
            if r.status_code == 200:
                raw = (r.json().get("content") or [{}])[0].get("text", "")
                data = json.loads(raw or "{}")
                return data if data.get("acao") else None
        elif provider == "gemini":
            m = model or os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={api_key}"
            r = requests.post(url, json={"contents": [{"parts": [{"text": f"{_intent_prompt}\n\n{user_msg}"}]}],
                "generationConfig": {"temperature": 0, "maxOutputTokens": 200}}, timeout=10)
            if r.status_code == 200:
                cand = (r.json().get("candidates") or [{}])[0]
                raw = " ".join(p.get("text", "") for p in ((cand.get("content") or {}).get("parts") or []))
                raw = raw.strip().lstrip("```json").lstrip("```").rstrip("```").strip()
                data = json.loads(raw or "{}")
                return data if data.get("acao") else None
    except Exception as e:
        _log.getLogger(__name__).debug("[IA-002] intent LLM falhou: %s", e)
    return None


def _log_interacao_ia(conn, uid: int, pergunta: str, resposta: str,
                       acao_executada: bool, provider: str, ms: int) -> None:
    """IA-007: registra interação com a IA para auditoria e melhoria contínua."""
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS ai_logs ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, "
            "usuario_id INTEGER NOT NULL, "
            "pergunta TEXT, resposta TEXT, "
            "acao_executada INTEGER DEFAULT 0, "
            "provider TEXT, ms_resposta INTEGER, "
            "criado_em TEXT NOT NULL DEFAULT (datetime('now')))"
        )
        conn.execute(
            "INSERT INTO ai_logs (usuario_id, pergunta, resposta, acao_executada, provider, ms_resposta) "
            "VALUES (?,?,?,?,?,?)",
            (uid, pergunta[:500], resposta[:1000], int(acao_executada), provider, ms)
        )
        conn.commit()
    except Exception:
        pass  # Log nunca deve quebrar o fluxo principal


# ─────────────────────────────────────────────────────────────────────────────
# Resposta principal do Assistente (com suporte a ações)
# ─────────────────────────────────────────────────────────────────────────────

def gerar_resposta_assistente(pergunta: str, snapshot: Dict[str, Any], cfg: dict,
                               conn=None, uid: int = 0,
                               historico: Optional[List[Dict]] = None) -> Dict[str, Any]:
    """
    Decide se usa provedor externo ou resposta local.
    v42: historico multi-turn (IA-001), LLM intent (IA-002), logging (IA-007).
    Retorna dict {resposta: str, acao_executada: bool, resultado_acao: dict|None}.
    """
    import time as _time
    _t0 = _time.monotonic()
    historico = historico or []

    habil = bool(int(cfg.get("ai_habilitada", 0)) == 1)
    provider = (cfg.get("ai_provider") or "off").strip().lower()
    model = (cfg.get("ai_model") or "").strip()
    key = ""
    if provider == "openai":   key = os.getenv("OPENAI_API_KEY", "").strip()
    elif provider == "gemini":  key = os.getenv("GEMINI_API_KEY", "").strip()
    elif provider == "anthropic": key = os.getenv("ANTHROPIC_API_KEY", "").strip()

    # 1. Detectar intenção de ação — IA-002: usa LLM quando disponível
    if conn is not None and uid:
        intencao = None
        if habil and provider not in ("off", "local") and key:
            intencao = _detectar_intencao_llm(pergunta, snapshot, provider, key, model)
        if intencao is None:
            intencao = _detectar_intencao(pergunta, snapshot)

        if intencao:
            resultado = executar_acao_ia(intencao, conn, uid)
            # Se a ação gera estado pendente (ex: exclusão aguardando confirmação),
            # propagar os dados ao snapshot para a próxima chamada
            if resultado.get("dados"):
                for k_snap, v_snap in resultado["dados"].items():
                    snapshot[k_snap] = v_snap
            ms = int((_time.monotonic() - _t0) * 1000)
            if conn:
                _log_interacao_ia(conn, uid, pergunta, resultado["mensagem"], resultado["ok"], f"acao:{intencao.get('acao')}", ms)
            return {
                "resposta": resultado["mensagem"],
                "acao_executada": resultado["ok"],
                "resultado_acao": resultado,
            }

    # 2. Resposta informativa (LLM ou local)
    if not habil or provider == "off":
        resposta = _resposta_local(pergunta, snapshot)
    elif provider == "local":
        resposta = _resposta_local(pergunta, snapshot)
    elif provider == "openai":
        if not key:
            resposta = "⚠️ O Assistente está ligado, mas falta a variável de ambiente OPENAI_API_KEY no servidor."
        else:
            resposta = _resposta_openai(pergunta, snapshot, key, model=model, historico=historico)
    elif provider == "gemini":
        if not key:
            resposta = "⚠️ O Assistente está ligado, mas falta a variável de ambiente GEMINI_API_KEY no servidor."
        else:
            resposta = _resposta_gemini(pergunta, snapshot, key, model=model)
    elif provider == "anthropic":
        if not key:
            resposta = "⚠️ O Assistente está ligado, mas falta a variável de ambiente ANTHROPIC_API_KEY no servidor."
        else:
            resposta = _resposta_claude(pergunta, snapshot, key, model=model, historico=historico)
    else:
        resposta = _resposta_local(pergunta, snapshot)

    ms = int((_time.monotonic() - _t0) * 1000)
    if conn and uid:
        _log_interacao_ia(conn, uid, pergunta, resposta, False, provider, ms)

    return {"resposta": resposta, "acao_executada": False, "resultado_acao": None}


# ─────────────────────────────────────────────────────────────────────────────
# Respostas locais (sem LLM)
# ─────────────────────────────────────────────────────────────────────────────

def _resposta_local(pergunta: str, snapshot: Dict[str, Any]) -> str:
    """IA-005: resposta local com roteamento por tópico."""
    p = (pergunta or "").lower()
    k = snapshot.get("kpis", {}) or {}
    saude = snapshot.get("saude_financeira", {}) or {}
    out_partes: List[str] = []

    # ── Roteamento por tópico (IA-005) ────────────────────────────────────
    if re.search(r"\bmeta[s]?\b|\bobjetivo[s]?\b|\bpoupan[cç]a\b", p):
        # Tópico: metas
        out_partes.append("<b>🎯 Suas metas</b>")
        reserva_pct = (k.get("reserva_atual", 0) / k.get("reserva_alvo", 1) * 100) if k.get("reserva_alvo", 0) > 0 else 0
        out_partes.append(f"• Reserva de emergência: {_fmt_brl(k.get('reserva_atual', 0))} de {_fmt_brl(k.get('reserva_alvo', 0))} ({reserva_pct:.0f}%)")
        taxa = k.get("taxa_poupanca_pct", 0)
        out_partes.append(f"• Taxa de poupança no mês: <b>{taxa}%</b>")
        if k.get("reserva_gap", 0) > 0:
            out_partes.append(f"• Faltam {_fmt_brl(k.get('reserva_gap', 0))} para completar a reserva.")
        if saude:
            out_partes.append(f"• Saúde financeira: {saude.get('nivel', '—')} ({saude.get('score', '—')}/100)")
        out_partes.append("<small class='text-muted'>Para metas específicas, acesse <b>Metas</b> no menu.</small>")

    elif re.search(r"\breserva\b|\bemerg[eê]ncia\b|\bcushion\b", p):
        # Tópico: reserva de emergência
        reserva_pct = (k.get("reserva_atual", 0) / k.get("reserva_alvo", 1) * 100) if k.get("reserva_alvo", 0) > 0 else 0
        out_partes.append("<b>🛡️ Reserva de Emergência</b>")
        out_partes.append(f"• Atual: <b>{_fmt_brl(k.get('reserva_atual', 0))}</b>")
        out_partes.append(f"• Alvo ({k.get('reserva_meses', 6)} meses de despesas): {_fmt_brl(k.get('reserva_alvo', 0))}")
        out_partes.append(f"• Progresso: <b>{reserva_pct:.0f}%</b>")
        if k.get("reserva_gap", 0) > 0:
            out_partes.append(f"• Gap: {_fmt_brl(k.get('reserva_gap', 0))} — tente automatizar aportes mensais.")
        else:
            out_partes.append("• ✅ Reserva completa!")

    elif re.search(r"\bor[çc]amento\b|\bestourou\b|\blimite\b|\btermômetro\b", p):
        # Tópico: orçamento
        out_partes.append("<b>📊 Status do Orçamento</b>")
        out_partes.append(f"• Despesas realizadas: {_fmt_brl(k.get('orcamento_realizado_despesas', 0))} de {_fmt_brl(k.get('orcamento_total_despesas', 0))}")
        out_partes.append(f"• Uso: <b>{k.get('orcamento_pct', 0)}%</b> · Restante: {_fmt_brl(k.get('orcamento_restante', 0))}")
        br = snapshot.get("burn_rate", {}) or {}
        if br.get("top_categorias_pct"):
            out_partes.append("<br><b>Top categorias</b>")
            for c in br["top_categorias_pct"][:5]:
                status_emoji = "🔴" if c.get("status") == "critical" else "🟠" if c.get("status") == "warning" else "🟢"
                out_partes.append(f"  {status_emoji} {c.get('nome')}: {c.get('pct', 0):.0f}%")

    elif re.search(r"\bsaldo\b|\bdispon[ií]vel\b|\bconta[s]?\b|\bdinheiro\b", p):
        # Tópico: saldo e contas
        out_partes.append("<b>💰 Saldo e Disponível</b>")
        out_partes.append(f"• Disponível em contas: <b>{_fmt_brl(k.get('disponivel', 0))}</b>")
        out_partes.append(f"• Investido: {_fmt_brl(k.get('investido', 0))}")
        out_partes.append(f"• Saldo do mês: {_fmt_brl(k.get('saldo_mes', 0))} (poupança: {k.get('taxa_poupanca_pct', 0)}%)")

    elif re.search(r"\búltim[ao][s]?\s*(gasto|transa|lançamento|despesa|receita)\b|\brecente[s]?\b", p):
        # Tópico: transações recentes
        txs = snapshot.get("ultimas_transacoes") or snapshot.get("transacoes_recentes") or []
        if txs:
            out_partes.append("<b>📋 Últimas transações</b>")
            for tx in txs[:7]:
                emoji = "📤" if tx.get("valor", 0) < 0 else "📥"
                out_partes.append(f"  {emoji} {tx.get('data','')[:10]} · {tx.get('descricao','')[:30]} · <b>{_fmt_brl(abs(tx.get('valor', 0)))}</b>")
        else:
            out_partes.append("Nenhuma transação recente encontrada no contexto atual.")

    # ── Bloco geral (sempre aparece ou quando nenhum tópico foi detectado) ─
    if not out_partes:
        out_partes.append("Aqui vai um resumo do seu mês:")
        out_partes.append(f"• Receitas: {_fmt_brl(k.get('receitas_mes', 0))}")
        out_partes.append(f"• Despesas: {_fmt_brl(k.get('despesas_mes', 0))}")
        out_partes.append(f"• Saldo: {_fmt_brl(k.get('saldo_mes', 0))} (poupança: {k.get('taxa_poupanca_pct', 0)}%)")
        out_partes.append(f"• Disponível (contas): {_fmt_brl(k.get('disponivel', 0))} | Investido: {_fmt_brl(k.get('investido', 0))}")
        out_partes.append(f"• Reserva: {_fmt_brl(k.get('reserva_atual', 0))} de {_fmt_brl(k.get('reserva_alvo', 0))} (gap: {_fmt_brl(k.get('reserva_gap', 0))})")
        if k.get("orcamento_total_despesas", 0) > 0:
            out_partes.append(f"• Orçamento (despesas): {k.get('orcamento_pct', 0)}% usado — restante {_fmt_brl(k.get('orcamento_restante', 0))}")
        if saude:
            out_partes.append(f"• Saúde financeira: {saude.get('nivel', '—')} ({saude.get('score', '—')}/100)")

    # ── Dicas contextuais ────────────────────────────────────────────────────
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

    dicas.append("💡 <b>Dica:</b> Você pode me pedir para criar contas, cartões, lançamentos, metas, orçamentos, lançamentos recorrentes e até <b>editar ou excluir</b> registros!")

    out = "<br>".join(out_partes)
    if dicas:
        out += "<hr class='my-2' style='border-color:var(--ab-border);'>"
        out += "<b>Sugestões rápidas</b><br>" + "<br>".join("• " + d for d in dicas[:4])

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


def _resposta_openai(pergunta: str, snapshot: Dict[str, Any], api_key: str,
                     model: str = "", historico: Optional[List[Dict]] = None) -> str:
    """Chama a API OpenAI. IA-001: suporte a historico multi-turn. Retry 1x após 429."""
    import time
    if requests is None:
        return "⚠️ Biblioteca 'requests' não está disponível no ambiente."
    m = model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions")

    # IA-001: construir histórico de mensagens
    messages: List[Dict] = [
        {"role": "system", "content": _SYSTEM_PROMPT_BASE},
        {"role": "user", "content": "SNAPSHOT_JSON:\n" + json.dumps(snapshot, ensure_ascii=False)},
    ]
    for h in (historico or [])[-10:]:
        role = h.get("role", "user")
        if role in ("user", "assistant"):
            messages.append({"role": role, "content": str(h.get("content", ""))[:800]})
    messages.append({"role": "user", "content": "PERGUNTA:\n" + pergunta})

    payload = {"model": m, "messages": messages, "temperature": 0.2, "max_tokens": 600}
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    def _fazer_chamada():
        return requests.post(url, headers=headers, json=payload, timeout=25)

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


def gerar_stream_openai(pergunta: str, snapshot: Dict[str, Any], api_key: str,
                        model: str = "", historico: Optional[List[Dict]] = None):
    """IA-006: stream SSE para OpenAI. Yields chunks de texto."""
    if requests is None:
        yield _resposta_local(pergunta, snapshot)
        return
    m = model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions")
    messages = [
        {"role": "system", "content": _SYSTEM_PROMPT_BASE},
        {"role": "user", "content": "SNAPSHOT_JSON:\n" + json.dumps(snapshot, ensure_ascii=False)},
    ]
    for h in (historico or [])[-10:]:
        if h.get("role") in ("user", "assistant"):
            messages.append({"role": h["role"], "content": str(h.get("content", ""))[:800]})
    messages.append({"role": "user", "content": pergunta})
    try:
        resp = requests.post(url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"model": m, "messages": messages, "temperature": 0.2, "max_tokens": 600, "stream": True},
            stream=True, timeout=30)
        for line in resp.iter_lines():
            if line and line.startswith(b"data: "):
                data_str = line[6:]
                if data_str == b"[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                    delta = (chunk.get("choices") or [{}])[0].get("delta", {}).get("content", "")
                    if delta:
                        yield delta
                except Exception:
                    pass
    except Exception:
        yield _resposta_local(pergunta, snapshot)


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


def _resposta_claude(pergunta: str, snapshot: Dict[str, Any], api_key: str,
                     model: str = "", historico: Optional[List[Dict]] = None) -> str:
    """Chama a API Anthropic (Claude). IA-001: suporte a historico multi-turn."""
    m = model or os.getenv("CLAUDE_MODEL", "claude-haiku-4-5-20251001")
    url = "https://api.anthropic.com/v1/messages"

    # IA-001: construir mensagens com histórico
    msgs: List[Dict] = [{"role": "user", "content": "SNAPSHOT_JSON:\n" + json.dumps(snapshot, ensure_ascii=False)}]
    msgs.append({"role": "assistant", "content": "Entendido. Analisei os dados financeiros. Pode fazer sua pergunta."})
    for h in (historico or [])[-10:]:
        if h.get("role") in ("user", "assistant"):
            msgs.append({"role": h["role"], "content": str(h.get("content", ""))[:800]})
    msgs.append({"role": "user", "content": pergunta})

    try:
        r = requests.post(url, json={
            "model": m, "max_tokens": 1024,
            "system": _SYSTEM_PROMPT_BASE,
            "messages": msgs,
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


def gerar_stream_claude(pergunta: str, snapshot: Dict[str, Any], api_key: str,
                        model: str = "", historico: Optional[List[Dict]] = None):
    """IA-006: stream SSE para Claude. Yields chunks de texto."""
    m = model or os.getenv("CLAUDE_MODEL", "claude-haiku-4-5-20251001")
    url = "https://api.anthropic.com/v1/messages"
    msgs = [{"role": "user", "content": "SNAPSHOT_JSON:\n" + json.dumps(snapshot, ensure_ascii=False)}]
    msgs.append({"role": "assistant", "content": "Entendido. Pode perguntar."})
    for h in (historico or [])[-10:]:
        if h.get("role") in ("user", "assistant"):
            msgs.append({"role": h["role"], "content": str(h.get("content", ""))[:800]})
    msgs.append({"role": "user", "content": pergunta})
    try:
        resp = requests.post(url,
            headers={"x-api-key": api_key, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"},
            json={"model": m, "max_tokens": 1024, "system": _SYSTEM_PROMPT_BASE,
                  "messages": msgs, "stream": True},
            stream=True, timeout=35)
        for line in resp.iter_lines():
            if not line:
                continue
            if line.startswith(b"data: "):
                try:
                    ev = json.loads(line[6:])
                    if ev.get("type") == "content_block_delta":
                        delta = ev.get("delta", {}).get("text", "")
                        if delta:
                            yield delta
                except Exception:
                    pass
    except Exception:
        yield _resposta_local(pergunta, snapshot)
