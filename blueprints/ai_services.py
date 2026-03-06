from __future__ import annotations

import json
import os
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

try:
    import requests  # type: ignore
except Exception:  # pragma: no cover
    requests = None  # type: ignore

from common import _visao_where
from services import _centavos_to_reais, _score_saude_financeira, _add_months
from services_v21_additions import burn_rate_info


def build_ai_snapshot(conn, uid: int, mes: str, cfg: dict, casa_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Monta um snapshot (preferencialmente agregado) para o Assistente.
    O objetivo é responder perguntas com contexto sem vazar dados demais.
    """
    date_expr = "COALESCE(data_pagamento, data_competencia)"
    where_visao, params_visao, modo_casa_eff, casa_id_eff = _visao_where(conn, uid)
    casa_id_use = casa_id_eff if casa_id is None else casa_id

    # Receita / despesa do mês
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

    # Disponível (soma das contas)
    contas = conn.execute("SELECT COALESCE(saldo_atual,0) AS s FROM contas WHERE usuario_id = ?", (uid,)).fetchall()
    disponivel = round(sum(_centavos_to_reais(r["s"], 0.0) for r in contas), 2)

    # Investido (último snapshot)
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

    # Reserva alvo/atual (igual config/dashboard)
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

    # Orçamento (totais)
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

    # Respeita modo casa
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

    # Burn-rate por categoria (para dicas rápidas)
    br = burn_rate_info(conn, uid, mes, casa_id_use)
    restante_orc = 0.0
    for c in br.get("categorias", []):
        try:
            restante_orc += max(0, (int(c.get("orc_centavos") or 0) - int(c.get("real_centavos") or 0))) / 100.0
        except Exception:
            pass
    restante_orc = round(restante_orc, 2)

    # Saúde financeira (score)
    saude = _score_saude_financeira(receitas, despesas, reserva_atual, reserva_alvo, metas_ativas=0)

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
    }

    # Se permitido, adiciona transações recentes (limitado)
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


def gerar_resposta_assistente(pergunta: str, snapshot: Dict[str, Any], cfg: dict) -> str:
    """
    Decide se usa provedor externo ou resposta local.
    - ai_habilitada + ai_provider != off -> tenta LLM
    - fallback: heurística local com base no snapshot
    """
    habil = bool(int(cfg.get("ai_habilitada", 0)) == 1)
    provider = (cfg.get("ai_provider") or "off").strip().lower()
    model = (cfg.get("ai_model") or "").strip()
    if not habil or provider == "off":
        return _resposta_local(pergunta, snapshot)

    # Local explícito
    if provider == "local":
        return _resposta_local(pergunta, snapshot)

    # Provedores externos
    if provider == "openai":
        key = os.getenv("OPENAI_API_KEY", "").strip()
        if not key:
            return "⚠️ O Assistente está ligado, mas falta a variável de ambiente OPENAI_API_KEY no servidor."
        return _resposta_openai(pergunta, snapshot, key, model=model)

    if provider == "gemini":
        key = os.getenv("GEMINI_API_KEY", "").strip()
        if not key:
            return "⚠️ O Assistente está ligado, mas falta a variável de ambiente GEMINI_API_KEY no servidor."
        return _resposta_gemini(pergunta, snapshot, key, model=model)

    # BUG-S03 FIX v32: Anthropic Claude estava definido mas nunca chamado
    if provider == "anthropic":
        key = os.getenv("ANTHROPIC_API_KEY", "").strip()
        if not key:
            return "⚠️ O Assistente está ligado, mas falta a variável de ambiente ANTHROPIC_API_KEY no servidor."
        return _resposta_claude(pergunta, snapshot, key, model=model)

    return _resposta_local(pergunta, snapshot)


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

    # Dicas simples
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
        dicas.insert(0, "Para uma resposta objetiva de compra, use o simulador “Cabe no bolso?” (ele considera orçamento, recorrentes e reserva).")

    out = "<br>".join(linhas)
    if dicas:
        out += "<hr class='my-2' style='border-color:var(--ab-border);'>"
        out += "<b>Sugestões rápidas</b><br>" + "<br>".join("• " + d for d in dicas[:4])

    return out


# ─────────────────────────────────────────────────────────────────────────────
# LLMs (opcionais)
# ─────────────────────────────────────────────────────────────────────────────

def _resposta_openai(pergunta: str, snapshot: Dict[str, Any], api_key: str, model: str = "") -> str:
    """Chama a API OpenAI. Trata 429 (rate-limit) individualmente.
    BUG-A02 FIX v34: retry automático 1x após 429 com backoff de 3 segundos.
    """
    import time
    if requests is None:
        return "⚠️ Biblioteca 'requests' não está disponível no ambiente."
    m = model or os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions")

    system = (
        "Você é um assistente financeiro dentro de um app de controle financeiro. "
        "Responda em português do Brasil, com objetividade, usando apenas os dados fornecidos no snapshot. "
        "Se faltar informação, diga o que faltou e sugira onde ver no sistema. "
        "Não invente números."
    )
    payload = {
        "model": m,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": "SNAPSHOT_JSON:\n" + json.dumps(snapshot, ensure_ascii=False)},
            {"role": "user", "content": "PERGUNTA:\n" + pergunta},
        ],
        "temperature": 0.2,
        "max_tokens": 450,
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}

    def _fazer_chamada():
        return requests.post(url, headers=headers, json=payload, timeout=20)

    try:
        r = _fazer_chamada()
        # BUG-A02 FIX v34: retry 1x após 429 com espera de 3s
        if r.status_code == 429:
            time.sleep(3)
            r = _fazer_chamada()
        # BUG-G02 FIX v33: tratamento granular de erros HTTP OpenAI
        if r.status_code == 429:
            local = _resposta_local(pergunta, snapshot)
            aviso = (
                "<hr class='my-2' style='border-color:var(--ab-border);'>"
                "<small class='text-muted'>⚠️ Limite de requisições da IA (OpenAI) atingido — "
                "resumo gerado localmente. Tente novamente em instantes.</small>"
            )
            return local + aviso
        if r.status_code >= 400:
            return f"⚠️ Erro no provedor OpenAI (HTTP {r.status_code}). Verifique a chave e o modelo."
        data = r.json()
        return (data.get("choices") or [{}])[0].get("message", {}).get("content", "").strip() or _resposta_local(pergunta, snapshot)
    except Exception:
        return _resposta_local(pergunta, snapshot)


def _resposta_gemini(pergunta: str, snapshot: Dict[str, Any], api_key: str, model: str = "") -> str:
    """Chama a API Gemini. Trata 429 (rate-limit) e 404 (modelo não encontrado) individualmente.
    BUG-A02 FIX v34: retry automático 1x após 429 com backoff de 3 segundos antes de fallback local.
    """
    import time
    if requests is None:
        return "⚠️ Biblioteca 'requests' não está disponível no ambiente."
    # BUG-G01 FIX v33: modelo padrão atualizado para gemini-2.0-flash
    # (gemini-1.5-flash foi descontinuado em 2026-01 → gerava HTTP 404)
    m = model or os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={api_key}"

    prompt = (
        "Você é um assistente financeiro dentro de um app. Responda em pt-BR, objetivo, "
        "sem inventar números e usando apenas o snapshot.\n\n"
        "SNAPSHOT_JSON:\n" + json.dumps(snapshot, ensure_ascii=False) +
        "\n\nPERGUNTA:\n" + pergunta
    )
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2, "maxOutputTokens": 450},
    }

    def _fazer_chamada():
        return requests.post(url, json=payload, timeout=20)

    try:
        r = _fazer_chamada()
        # BUG-A02 FIX v34: retry 1x após 429 com espera de 3s (backoff simples)
        if r.status_code == 429:
            time.sleep(3)
            r = _fazer_chamada()
        # BUG-G02 FIX v33: tratamento granular de erros HTTP Gemini
        if r.status_code == 429:
            # Ainda 429 após retry → fallback local com aviso
            local = _resposta_local(pergunta, snapshot)
            aviso = (
                "<hr class='my-2' style='border-color:var(--ab-border);'>"
                "<small class='text-muted'>⚠️ Limite de requisições da IA atingido — "
                "resumo gerado localmente. Aguarde alguns minutos e tente novamente.</small>"
            )
            return local + aviso
        if r.status_code == 404:
            return (
                f"⚠️ Modelo Gemini '<b>{m}</b>' não encontrado (HTTP 404). "
                "Acesse <b>Configurações → IA</b> e altere o modelo para "
                "<code>gemini-2.0-flash</code> ou <code>gemini-2.0-flash-lite</code>."
            )
        if r.status_code == 401 or r.status_code == 403:
            return "⚠️ Chave da API Gemini inválida ou sem permissão (HTTP " + str(r.status_code) + "). Verifique a variável GEMINI_API_KEY."
        if r.status_code >= 400:
            return f"⚠️ Erro no provedor Gemini (HTTP {r.status_code}). Verifique a chave e o modelo."
        data = r.json()
        # caminho mais comum
        cand = (data.get("candidates") or [{}])[0]
        parts = ((cand.get("content") or {}).get("parts") or [])
        text = " ".join((p.get("text") or "") for p in parts).strip()
        return text or _resposta_local(pergunta, snapshot)
    except Exception:
        return _resposta_local(pergunta, snapshot)


def _fmt_brl(v: Any) -> str:
    try:
        f = float(v or 0)
    except Exception:
        f = 0.0
    s = f"{f:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"R$ {s}"


# ── v26: Provedor Anthropic Claude ────────────────────────────────────────

def _resposta_claude(pergunta: str, snapshot: Dict[str, Any], api_key: str, model: str = "") -> str:
    """Chama a API da Anthropic (Claude) para responder perguntas financeiras.
    BUG-A03 FIX v34: modelo padrão corrigido — claude-haiku-4-5-20251001 não existe;
    usar claude-3-haiku-20240307 (estável) ou claude-haiku-3-5-20241022.
    """
    import requests, json as _json
    m = model or os.getenv("CLAUDE_MODEL", "claude-3-haiku-20240307")
    url = "https://api.anthropic.com/v1/messages"

    system_prompt = (
        "Você é um assistente financeiro pessoal brasileiro. "
        "Analise os dados financeiros do usuário (snapshot JSON) e responda de forma objetiva, "
        "em português do Brasil, com dicas práticas e personalizadas. "
        "Nunca invente números — use apenas os dados do snapshot."
    )
    user_content = (
        f"SNAPSHOT_JSON:\n{_json.dumps(snapshot, ensure_ascii=False)}\n\n"
        f"PERGUNTA: {pergunta}"
    )
    try:
        r = requests.post(url, json={
            "model": m,
            "max_tokens": 1024,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_content}],
        }, headers={
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }, timeout=30)
        if r.status_code != 200:
            return f"⚠️ Erro no provedor Claude (HTTP {r.status_code}). Verifique a chave."
        data = r.json()
        return (data.get("content") or [{}])[0].get("text", "").strip() or _resposta_local(pergunta, snapshot)
    except Exception:
        return _resposta_local(pergunta, snapshot)
