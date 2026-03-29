from __future__ import annotations

import json
import logging
import os
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

_log = logging.getLogger(__name__)

try:
    import requests  # type: ignore
except Exception:  # TODO(v54): narrow exception type:
    requests = None  # type: ignore

from common import _visao_where, _lancamentos_sql_ctx, _fetch_categorias_visiveis
from financial_queries import resumo_fluxo_mes, transacoes_recentes, media_movimento_3m
from patrimonio_snapshots import investido_total_cent
from services import _centavos_to_reais, _score_saude_financeira, _add_months, _normalizar_valor_por_categoria
from flow_utils import resolver_categoria, resolver_meio_pagamento, criar_lancamento_simples, criar_recorrencia, dia_referencia_para_recorrencia
from services_v21_additions import burn_rate_info
from constants import ConfiguracoesPadrao
from taxonomy import canonicalize_category_name, category_match_key

# ─────────────────────────────────────────────────────────────────────────────
# Função Escudo: Limpa lixo invisível (espaços/enters) das variáveis do Railway
# ─────────────────────────────────────────────────────────────────────────────
def _limpar_var(v: Any) -> str:
    if not v:
        return ""
    return str(v).strip().replace("\n", "").replace("\r", "").replace(" ", "").replace('"', '').replace("'", "")

# ─────────────────────────────────────────────────────────────────────────────
# Snapshot financeiro (contexto para a IA)
# ─────────────────────────────────────────────────────────────────────────────
def build_ai_snapshot(conn, uid: int, mes: str, cfg: dict, casa_id: Optional[str] = None) -> Dict[str, Any]:
    _, lanc_expr = _lancamentos_sql_ctx(conn, "ai_services:build_ai_snapshot")
    date_expr = lanc_expr["date_ref"]
    realizado_expr = lanc_expr["realizado"]
    where_visao, params_visao, modo_casa_eff, casa_id_eff = _visao_where(conn, uid)
    casa_id_use = casa_id_eff if casa_id is None else casa_id

    fluxo_mes = resumo_fluxo_mes(conn, uid, mes, contexto='ai_services:build_ai_snapshot:fluxo')
    receitas = _centavos_to_reais(fluxo_mes['entradas_cent'], 0.0)
    despesas = _centavos_to_reais(fluxo_mes['saidas_cent'], 0.0)
    saldo = round(receitas - despesas, 2)
    taxa_poupanca = round(((receitas - despesas) / receitas * 100.0), 1) if receitas > 0 else 0.0

    contas = conn.execute("SELECT COALESCE(saldo_atual,0) AS s FROM contas WHERE usuario_id = ?", (uid,)).fetchall()
    disponivel = round(sum(_centavos_to_reais(r["s"], 0.0) for r in contas), 2)

    investido = 0.0
    try:
        investido = round(_centavos_to_reais(investido_total_cent(conn, uid, contexto='ai_services:investido_total'), 0.0), 2)
    except Exception as _e:
        _log.warning("[ai_services] patrimônio investido indisponível: %s", _e)
        investido = 0.0

    hoje = date.today()
    m1 = (hoje.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    media = media_movimento_3m(conn, uid, 'saida', m1, contexto='ai_services:build_ai_snapshot:media')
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
    filtro_real = "" if incluir_pendentes else f" AND COALESCE({realizado_expr},'SIM') = 'SIM' "

    where_casa = ""
    params_casa: List[Any] = []
    if casa_id_use:
        where_casa = f" AND ({lanc_expr['casa_id']} = ? OR {lanc_expr['compartilhada']} = 1)"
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
        except Exception as _e:
            _log.debug("[ai_services] restante_orc cat=%s: %s", c.get("nome"), _e)
    restante_orc = round(restante_orc, 2)

    saude = _score_saude_financeira(receitas, despesas, reserva_atual, reserva_alvo, metas_ativas=0)

    lista_contas = [dict(r) for r in conn.execute("SELECT id, nome FROM contas WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall()]
    lista_cartoes = [dict(r) for r in conn.execute("SELECT id, nome FROM cartoes WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall()]
    lista_categorias = [dict(r) for r in conn.execute("SELECT id, nome, tipo FROM categorias WHERE (usuario_id=? OR usuario_id IS NULL) AND ativo=1 ORDER BY nome", (uid,)).fetchall()]

    snap: Dict[str, Any] = {
        "mes": mes,
        "kpis": {
            "receitas_mes": round(receitas, 2), "despesas_mes": round(despesas, 2), "saldo_mes": saldo,
            "taxa_poupanca_pct": taxa_poupanca, "disponivel": disponivel, "investido": investido,
            "reserva_atual": round(reserva_atual, 2), "reserva_alvo": reserva_alvo, "reserva_gap": reserva_gap,
            "orcamento_total_despesas": round(total_orc_desp, 2), "orcamento_realizado_despesas": round(total_real_desp, 2),
            "orcamento_pct": orc_pct, "orcamento_restante": restante_orc,
        },
        "saude_financeira": saude,
        "burn_rate": {
            "dias_restantes": br.get("dias_restantes"),
            "top_categorias_pct": [{"nome": c.get("nome"), "pct": c.get("pct"), "status": c.get("status"), "esgota_em_dias": c.get("esgota_em_dias", 999)} for c in (br.get("categorias") or [])[:6]],
        },
        "contas_disponiveis": lista_contas, "cartoes_disponiveis": lista_cartoes, "categorias_disponiveis": lista_categorias[:30],
    }

    rows_ult = transacoes_recentes(conn, uid, contexto='ai_services:build_ai_snapshot:ultimas', limite=10)
    snap["ultimas_transacoes"] = [{"data": r["data"], "descricao": r["descricao"][:80], "valor": round(_centavos_to_reais(r["valor_cent"], 0.0), 2), "categoria": r["categoria"][:60]} for r in rows_ult]

    # Metas financeiras
    try:
        rows_metas = conn.execute(
            "SELECT nome, valor_alvo, COALESCE(valor_atual, 0) AS acumulado, data_prazo AS prazo FROM metas WHERE usuario_id=? AND ativa=1 ORDER BY data_prazo LIMIT 10",
            (uid,)
        ).fetchall()
        snap["metas"] = [{"nome": r["nome"], "alvo": round(_centavos_to_reais(r["valor_alvo"], 0.0), 2), "acumulado": round(_centavos_to_reais(r["acumulado"] or 0, 0.0), 2), "prazo": (r["prazo"] or "")[:10]} for r in rows_metas]
    except Exception as _e:
        _log.warning("[ai_services] snapshot metas falhou: %s", _e)
        snap["metas"] = []

    # Assinaturas recorrentes ativas
    try:
        rows_rec = conn.execute(
            "SELECT descricao, valor, dia_vencimento FROM recorrentes WHERE usuario_id=? AND COALESCE(ativo,1)=1 ORDER BY dia_vencimento LIMIT 15",
            (uid,)
        ).fetchall()
        snap["assinaturas"] = [{"descricao": r["descricao"], "valor": round(_centavos_to_reais(r["valor"], 0.0), 2), "dia": r["dia_vencimento"]} for r in rows_rec]
    except Exception as _e:
        _log.warning("[ai_services] snapshot assinaturas falhou: %s", _e)
        snap["assinaturas"] = []

    scope = (cfg.get("ai_scope") or "aggregates").strip().lower()
    if scope in ("transactions_last_30", "transactions_last_90"):
        dias = 30 if scope == "transactions_last_30" else 90
        desde = (date.today() - timedelta(days=dias)).strftime("%Y-%m-%d")
        rows_tx = transacoes_recentes(conn, uid, contexto='ai_services:build_ai_snapshot:tx', limite=60, desde=desde)
        snap["transacoes_recentes"] = [{"data": r["data"], "descricao": r["descricao"][:120], "valor": round(_centavos_to_reais(r["valor_cent"], 0.0), 2), "categoria": r["categoria"][:60]} for r in rows_tx]

    return snap

# ─────────────────────────────────────────────────────────────────────────────
# SISTEMA DE AÇÕES (IA Agêntica)
# ─────────────────────────────────────────────────────────────────────────────
_RE_VALOR = re.compile(r"R?\$?\s*([\d]{1,3}(?:[.,\d]*))", re.IGNORECASE)
_VALORES_EXTENSO: Dict[str, float] = {"um": 1, "dois": 2, "tres": 3, "três": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10, "vinte": 20, "trinta": 30, "quarenta": 40, "cinquenta": 50, "sessenta": 60, "setenta": 70, "oitenta": 80, "noventa": 90, "cem": 100, "cento": 100, "duzentos": 200, "duzentas": 200, "trezentos": 300, "quatrocentos": 400, "quinhentos": 500, "seiscentos": 600, "setecentos": 700, "oitocentos": 800, "novecentos": 900, "mil": 1000}

def _extrair_valor_reais(texto: str) -> Optional[float]:
    for m in _RE_VALOR.finditer(texto):
        try: return float(m.group(1).replace(".", "").replace(",", "."))
        except (ValueError, AttributeError): pass
    t = texto.lower()
    for palavra, valor in sorted(_VALORES_EXTENSO.items(), key=lambda x: -x[1]):
        if re.search(r"\b" + palavra + r"\b", t): return float(valor)
    return None

def _fmt_brl(v: Any) -> str:
    try: f = float(v or 0)
    except (ValueError, TypeError): f = 0.0
    return f"R$ {f:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

def _detectar_intencao(texto: str, snapshot: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    t = texto.lower().strip()
    if re.search(r"\bconfirm[ao]\b|\bsim\b|\bpode\s+excluir\b|\bpode\s+apagar\b", t):
        if snapshot.get("_pendente_exclusao"): return {"acao": "confirmar_exclusao", "params": snapshot["_pendente_exclusao"]}
    if re.search(r"(excluir|apagar|deletar|remover|cancela[r]?)\s.*(lançamento|gasto|despesa|receita)", t):
        desc_m = re.search(r"(?:excluir|apagar|deletar|remover|cancelar)\s+(?:o\s+|a\s+)?(?:lançamento\s+(?:de\s+)?)?(.{3,60})", texto, re.IGNORECASE)
        return {"acao": "excluir_lancamento", "params": {"descricao_hint": desc_m.group(1).strip() if desc_m else ""}}
    if re.search(r"(editar|alterar|corrigir|mudar|atualizar)\s.*(lançamento|gasto|despesa|valor|descrição)", t):
        valor = _extrair_valor_reais(texto)
        desc_m = re.search(r"(?:editar|alterar|corrigir|mudar|atualizar)\s+(?:o\s+|a\s+)?(?:lançamento\s+)?(.{3,60})", texto, re.IGNORECASE)
        return {"acao": "editar_lancamento", "params": {"descricao_hint": desc_m.group(1).strip() if desc_m else "", "novo_valor": valor}}
    if re.search(r"(marcar?\s+(?:como\s+)?pag[oa]|paguei\s+a\s+conta|efetivar|realizei?\s+o\s+pagamento)", t):
        desc_m = re.search(r"(?:marcar?|paguei|efetivar)\s+(?:como\s+pago\s+)?(?:a\s+)?(.{3,60})", texto, re.IGNORECASE)
        return {"acao": "marcar_pago", "params": {"descricao_hint": desc_m.group(1).strip() if desc_m else ""}}
    if re.search(r"(recorrente|todo\s+m[eê]s|mensalmente|todo\s+dia|todo\s+ano|anualmente|toda\s+semana|semanalmente)", t):
        valor = _extrair_valor_reais(texto)
        if valor:
            sinal = -1 if bool(re.search(r"(pago|pagar|despesa|gasto|conta|aluguel|mensalidade)", t)) else 1
            desc_m = re.search(r"(?:recorrente\s+de\s+|todo\s+m[eê]s\s+)?(?:R?\$?\s*[\d.,]+\s+(?:reais?\s+)?)?(?:de\s+|para\s+)?(.{3,50})", texto, re.IGNORECASE)
            dia_m = re.search(r"\b(?:dia\s+)?(\d{1,2})\b", t)
            per = "semanal" if re.search(r"semanal|toda\s+semana", t) else "anual" if re.search(r"anual|todo\s+ano", t) else "mensal"
            return {"acao": "criar_recorrente", "params": {"valor_reais": round(valor * sinal, 2), "descricao": desc_m.group(1).strip() if desc_m else texto[:60], "dia": int(dia_m.group(1)) if dia_m and 1<=int(dia_m.group(1))<=31 else 1, "periodicidade": per}}
    if re.search(r"(criar|adicionar|cadastrar|nova?)\s+conta", t):
        valor = _extrair_valor_reais(texto) or 0.0
        nome_match = re.search(r"conta\s+(?:corrente|poupança|poupanca|investimento|digital)?\s*(?:no?|na|do?|da|em)?\s*([A-Za-zÀ-ú\s]{2,30})", texto, re.IGNORECASE)
        tipo = "poupança" if re.search(r"poupan[çc]a", t) else "investimento" if re.search(r"investimento", t) else "digital" if re.search(r"digital", t) else "corrente"
        return {"acao": "criar_conta", "params": {"nome": nome_match.group(1).strip() if nome_match else "Nova Conta", "tipo": tipo, "saldo_inicial": valor}}
    if re.search(r"(criar|adicionar|cadastrar|novo?)\s+cart[aã]o", t):
        valor = _extrair_valor_reais(texto) or 0.0
        nome_m = re.search(r"cart[aã]o\s+(?:de\s+cr[eé]dito\s+)?(?:do?|da|no?|na|em)?\s*([A-Za-zÀ-ú\s]{2,30})", texto, re.IGNORECASE)
        fech_m, venc_m = re.search(r"fechamento\s+(?:dia\s+)?(\d{1,2})", t), re.search(r"vencimento\s+(?:dia\s+)?(\d{1,2})", t)
        contas = snapshot.get("contas_disponiveis", [])
        return {"acao": "criar_cartao", "params": {"nome": nome_m.group(1).strip().title() if nome_m else "Novo Cartão", "limite": valor, "dia_fechamento": int(fech_m.group(1)) if fech_m else 5, "dia_vencimento": int(venc_m.group(1)) if venc_m else 12, "id_conta": contas[0]["id"] if contas else None}}
    if re.search(r"(lançar|registrar|adicionar|anotar|paguei|recebi|gastei|comprei)\s", t):
        valor = _extrair_valor_reais(texto)
        if valor:
            sinal = -1 if bool(re.search(r"(paguei|gastei|despesa|comprei|lancei|registre?\s+despesa)", t)) else 1
            desc_m = re.search(r"(?:lançar?|registrar?|paguei|recebi|gastei|comprei)\s+(?:R?\$?\s*[\d.,]+\s+(?:reais?\s+)?)?(?:de?\s+|no?\s+|na?\s+|para\s+|com\s+)?(.{3,50})", texto, re.IGNORECASE)
            data = (date.today() - timedelta(days=1)).isoformat() if re.search(r"\bontem\b", t) else date.today().isoformat()
            return {"acao": "criar_lancamento", "params": {"valor_reais": round(valor * sinal, 2), "descricao": re.sub(r"\s+(hoje|ontem|amanhã)\s*$", "", desc_m.group(1).strip() if desc_m else texto[:60], flags=re.IGNORECASE).strip(), "data": data}}
    if re.search(r"(criar|adicionar|nova?)\s+meta", t):
        valor = _extrair_valor_reais(texto) or 0.0
        nome_m = re.search(r"meta\s+(?:de\s+)?(?:para\s+)?([A-Za-zÀ-ú\s]{2,40})", texto, re.IGNORECASE)
        prazo_m = re.search(r"(\d{4}-\d{2}-\d{2}|\d{2}/\d{2}/\d{4})", texto)
        return {"acao": "criar_meta", "params": {"nome": nome_m.group(1).strip() if nome_m else "Nova Meta", "valor_alvo": valor, "data_prazo": prazo_m.group(1) if prazo_m else None}}
    if re.search(r"(criar|definir|ajustar|setar|configurar)\s+or[çc]amento", t):
        valor = _extrair_valor_reais(texto) or 0.0
        cat_m = re.search(r"or[çc]amento\s+(?:de\s+)?(?:para\s+)?(?:R?\$?\s*[\d.,]+\s+(?:reais?\s+)?para\s+)?([A-Za-zÀ-ú\s]{2,40})", texto, re.IGNORECASE)
        cat_nome = cat_m.group(1).strip() if cat_m else ""
        id_cat = next((c["id"] for c in snapshot.get("categorias_disponiveis", []) if cat_nome.lower() in c["nome"].lower()), None)
        return {"acao": "criar_orcamento", "params": {"valor": valor, "id_categoria": id_cat, "cat_nome": cat_nome, "ano_mes": datetime.now().strftime("%Y-%m")}}
    if re.search(r"(criar|adicionar|nova?)\s+categoria", t):
        nome_m = re.search(r"categoria\s+(?:de\s+)?(?:para\s+)?(?:chamada?\s+|nome\s+)?([A-Za-zÀ-ú\s]{2,40})", texto, re.IGNORECASE)
        return {"acao": "criar_categoria", "params": {"nome": nome_m.group(1).strip() if nome_m else "Nova Categoria", "tipo": "Receita" if re.search(r"receita", t) else "Despesa"}}
    return None

def executar_acao_ia(intencao: Dict[str, Any], conn, uid: int) -> Dict[str, Any]:
    acao, params = intencao.get("acao"), intencao.get("params", {})
    _, lanc_expr = _lancamentos_sql_ctx(conn, f"ai_services:acao:{acao or 'desconhecida'}")
    try:
        if acao == "excluir_lancamento":
            hint = (params.get("descricao_hint") or "").strip()
            rows = conn.execute("SELECT id, descricao, valor, data_competencia FROM lancamentos WHERE usuario_id=? AND descricao LIKE ? ORDER BY data_competencia DESC LIMIT 3", (uid, f"%{hint[:40]}%")).fetchall()
            if not rows: return {"ok": False, "mensagem": f"⚠️ Nenhum lançamento encontrado com '{hint}'."}
            r = rows[0]
            tipo = "📤 Despesa" if r["valor"] < 0 else "📥 Receita"
            return {"ok": True, "mensagem": f"⚠️ **Confirmar exclusão?**\n\n{tipo}: **{r['descricao']}** — {_fmt_brl(abs(r['valor'])/100)}\nData: {r['data_competencia']}\n\n👉 Responda **confirmar exclusão** para deletar.", "dados": {"_pendente_exclusao": {"id": r["id"], "descricao": r["descricao"]}}, "requer_confirmacao": True}

        elif acao == "confirmar_exclusao":
            if not params.get("id"): return {"ok": False, "mensagem": "⚠️ Nenhuma exclusão pendente."}
            conn.execute("DELETE FROM lancamentos WHERE id=? AND usuario_id=?", (params["id"], uid))
            conn.commit()
            return {"ok": True, "mensagem": f"✅ Lançamento **{params.get('descricao', 'lançamento')}** excluído.", "dados": {}}

        elif acao == "editar_lancamento":
            hint = (params.get("descricao_hint") or "").strip()
            rows = conn.execute("SELECT id, descricao, valor FROM lancamentos WHERE usuario_id=? AND descricao LIKE ? ORDER BY data_competencia DESC LIMIT 1", (uid, f"%{hint[:40]}%")).fetchall()
            if not rows: return {"ok": False, "mensagem": f"⚠️ Lançamento '{hint}' não encontrado."}
            if params.get("novo_valor") is not None:
                sinal = -1 if rows[0]["valor"] < 0 else 1
                conn.execute("UPDATE lancamentos SET valor=? WHERE id=? AND usuario_id=?", (int(round(abs(float(params["novo_valor"])) * 100 * sinal)), rows[0]["id"], uid))
                conn.commit()
                return {"ok": True, "mensagem": f"✅ **{rows[0]['descricao']}** atualizado para **{_fmt_brl(abs(params['novo_valor']))}**", "dados": {}}
            return {"ok": False, "mensagem": "⚠️ Informe o novo valor."}

        elif acao == "marcar_pago":
            hint = (params.get("descricao_hint") or "").strip()
            rows = conn.execute(f"SELECT id, descricao, valor FROM lancamentos WHERE usuario_id=? AND COALESCE({lanc_expr['realizado']},'SIM')='NAO' AND descricao LIKE ? ORDER BY COALESCE({lanc_expr['vencimento']}, data_competencia) ASC LIMIT 1", (uid, f"%{hint[:40]}%")).fetchall() or conn.execute(f"SELECT id, descricao, valor FROM lancamentos WHERE usuario_id=? AND COALESCE({lanc_expr['realizado']},'SIM')='NAO' ORDER BY COALESCE({lanc_expr['vencimento']}, data_competencia) ASC LIMIT 1", (uid,)).fetchall()
            if not rows: return {"ok": False, "mensagem": "⚠️ Nenhum lançamento pendente."}
            conn.execute("UPDATE lancamentos SET realizado='SIM', data_pagamento=? WHERE id=? AND usuario_id=?", (date.today().isoformat(), rows[0]["id"], uid))
            conn.commit()
            return {"ok": True, "mensagem": f"✅ **{rows[0]['descricao']}** marcado como pago!", "dados": {}}

        elif acao == "criar_recorrente":
            from common import gerar_recorrentes_do_mes
            id_cat, id_sub = resolver_categoria(conn, uid, params.get("id_categoria"), params.get("id_subcategoria"), params.get("categoria") or "")
            meio = resolver_meio_pagamento(conn, uid, params.get("meio_pagamento") or "", params.get("nome_conta") or "", params.get("nome_cartao") or "")
            valor_base = int(round(float(params.get("valor_reais") or 0) * 100))
            valor_cent = _normalizar_valor_por_categoria(conn, id_cat, valor_base) if id_cat else valor_base
            periodicidade = (params.get("periodicidade") or params.get("periodicidade_recorrencia") or "mensal").strip().lower()
            if periodicidade not in {"mensal", "semanal", "anual"}:
                periodicidade = "mensal"
            dia = min(max(1, int(params.get("dia") or date.today().day or 1)), 31)
            rec_id = criar_recorrencia(
                conn,
                uid,
                descricao=params.get("descricao", "Recorrência"),
                valor_centavos=valor_cent,
                id_categoria=id_cat,
                id_subcategoria=id_sub,
                meio_pagamento=meio,
                dia_vencimento=dia,
                frequencia=periodicidade,
                debito_automatico=1 if params.get("debito_automatico") else 0,
                dia_semana=int(params.get("dia_semana")) if str(params.get("dia_semana") or "").isdigit() else None,
                mes_vencimento=int(params.get("mes_vencimento")) if str(params.get("mes_vencimento") or "").isdigit() else None,
            )
            mes_atual = date.today().strftime("%Y-%m")
            gerar_recorrentes_do_mes(conn, uid, mes_atual)
            conn.commit()
            return {
                "ok": True,
                "mensagem": f"✅ Recorrência criada e programada!\n**{_fmt_brl(abs(valor_cent/100))}** — {params.get('descricao')}",
                "dados": {"id": rec_id, "url": f"/recorrentes?highlight={rec_id}"},
                "acao": acao,
            }

        elif acao == "criar_conta":
            saldo_inicial = int(round(float(params.get("saldo_inicial") or 0) * 100))
            cur = conn.execute("INSERT INTO contas (nome, saldo_inicial, saldo_atual, usuario_id) VALUES (?,?,?,?)", (params.get("nome", "Conta"), saldo_inicial, saldo_inicial, uid))
            conn.commit()
            conta_id = int(cur.lastrowid)
            return {"ok": True, "mensagem": f"✅ Conta **{params.get('nome')}** criada.", "dados": {"id": conta_id, "url": f"/conta-cartao?highlight=conta_{conta_id}"}, "acao": acao}

        elif acao == "criar_cartao":
            id_conta = params.get("id_conta")
            if not id_conta:
                nome_conta = params.get("nome_conta") or ""
                if nome_conta:
                    row = conn.execute("SELECT id FROM contas WHERE usuario_id=? AND LOWER(nome) LIKE ? LIMIT 1", (uid, f"%{nome_conta.lower()}%")).fetchone()
                    if row: id_conta = row["id"]
            if not id_conta:
                row = conn.execute("SELECT id FROM contas WHERE usuario_id=? ORDER BY id LIMIT 1", (uid,)).fetchone()
                if row: id_conta = row["id"]
            if not id_conta:
                return {"ok": False, "mensagem": "⚠️ Nenhuma conta bancária encontrada. Crie uma conta primeiro."}
            cur = conn.execute("INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id) VALUES (?,?,?,?,?,?)", (params.get("nome", "Cartão"), int(round(float(params.get("limite") or 0) * 100)), max(1, min(int(params.get("dia_fechamento") or 5), 31)), max(1, min(int(params.get("dia_vencimento") or 12), 31)), id_conta, uid))
            conn.commit()
            cartao_id = int(cur.lastrowid)
            return {"ok": True, "mensagem": f"✅ Cartão **{params.get('nome')}** criado com sucesso!", "dados": {"id": cartao_id, "url": f"/conta-cartao?highlight=cartao_{cartao_id}"}, "acao": acao}

        elif acao == "criar_lancamento":
            valor_reais = float(params.get("valor_reais") or 0)
            data_lanc = params.get("data") or date.today().isoformat()
            id_cat, id_sub = resolver_categoria(conn, uid, params.get("id_categoria"), params.get("id_subcategoria"), params.get("categoria") or "")
            meio = resolver_meio_pagamento(conn, uid, params.get("meio_pagamento") or "", params.get("nome_conta") or "", params.get("nome_cartao") or "")
            valor_cent = _normalizar_valor_por_categoria(conn, id_cat, int(round(valor_reais * 100)))
            lanc_id = criar_lancamento_simples(
                conn,
                uid,
                valor_centavos=valor_cent,
                descricao=params.get("descricao", "Lançamento"),
                data_competencia=data_lanc,
                id_categoria=id_cat,
                id_subcategoria=id_sub,
                meio_pagamento=meio,
                realizado=params.get("realizado") or "SIM",
                cliente_fornecedor=params.get("cliente_fornecedor"),
                notas=params.get("notas"),
                tags=params.get("tags"),
            )
            rec_id = None
            periodicidade = (params.get("periodicidade") or params.get("periodicidade_recorrencia") or "").strip().lower()
            if periodicidade in {"mensal", "semanal", "anual"}:
                dia_venc, dia_semana, mes_vencimento = dia_referencia_para_recorrencia(data_lanc, periodicidade)
                rec_id = criar_recorrencia(
                    conn,
                    uid,
                    descricao=params.get("descricao", "Lançamento"),
                    valor_centavos=valor_cent,
                    id_categoria=id_cat,
                    id_subcategoria=id_sub,
                    meio_pagamento=meio,
                    dia_vencimento=dia_venc,
                    frequencia=periodicidade,
                    debito_automatico=1 if params.get("debito_automatico") else 0,
                    dia_semana=dia_semana,
                    mes_vencimento=mes_vencimento,
                )
                conn.execute("UPDATE lancamentos SET recorrente=1, periodicidade=? WHERE id=? AND usuario_id=?", (periodicidade, lanc_id, uid))
            conn.commit()
            tipo = "entrada" if valor_cent > 0 else "saída"
            return {
                "ok": True,
                "mensagem": f"✅ Registrado: **{_fmt_brl(abs(valor_reais))}** — {params.get('descricao')} ({tipo})",
                "dados": {"id": lanc_id, "url": f"/lancamentos?highlight={lanc_id}", "recorrente_id": rec_id},
                "acao": "criar_lancamento",
                "preview": {
                    "descricao": params.get("descricao", "Lançamento"),
                    "valor_reais": round(abs(valor_cent) / 100, 2),
                    "data": data_lanc,
                    "tipo": tipo,
                    "meio_pagamento": meio,
                },
            }

        elif acao == "criar_meta":
            conn.execute("INSERT INTO metas (usuario_id, nome, valor_alvo, valor_atual, data_prazo, ativa) VALUES (?,?,?,0,?,1)", (uid, params.get("nome", "Meta"), int(round(float(params.get("valor_alvo") or 0) * 100)), params.get("data_prazo")))
            conn.commit()
            return {"ok": True, "mensagem": f"✅ Meta **{params.get('nome')}** criada.", "dados": {}}

        elif acao == "criar_orcamento":
            if not params.get("id_categoria"): return {"ok": False, "mensagem": f"⚠️ Categoria '{params.get('cat_nome')}' não encontrada."}
            conn.execute("INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, valor) VALUES (?,?,?,?) ON CONFLICT(usuario_id, ano_mes, id_categoria, id_subcategoria) DO UPDATE SET valor=excluded.valor", (uid, params.get("ano_mes", datetime.now().strftime("%Y-%m")), params["id_categoria"], int(round(float(params.get("valor") or 0) * 100))))
            conn.commit()
            return {"ok": True, "mensagem": f"✅ Orçamento definido para **{params.get('cat_nome')}**.", "dados": {}}

        elif acao == "criar_categoria":
            tipo = params.get("tipo", "Despesa")
            nome = canonicalize_category_name(tipo, params.get("nome", "Categoria"))
            tipo_key, nome_key = category_match_key(tipo, nome)
            existentes = _fetch_categorias_visiveis(conn, uid)
            existente = next((c for c in existentes if category_match_key(c.get("tipo"), c.get("nome")) == (tipo_key, nome_key)), None)
            if existente:
                return {"ok": False, "mensagem": f"⚠️ A categoria '{existente.get('nome')}' já existe."}
            cur = conn.execute("INSERT INTO categorias (nome, tipo, usuario_id, ativo) VALUES (?,?,?,1)", (nome, tipo, uid))
            conn.commit()
            cat_id = int(cur.lastrowid)
            return {"ok": True, "mensagem": f"✅ Categoria **{nome}** criada.", "dados": {"id": cat_id, "url": f"/categorias?highlight={cat_id}"}, "acao": acao}

    except Exception as e:
        return {"ok": False, "mensagem": f"❌ Erro na ação: {e}"}
    return {"ok": False, "mensagem": "Ação desconhecida."}

def _extrair_json_do_texto(texto: str) -> Optional[Dict]:
    """Extrai o primeiro objeto JSON válido de uma string, ignorando markdown."""
    if not texto:
        return None
    # Tenta extrair JSON de dentro de blocos ```json ... ``` ou ``` ... ```
    for pat in [r"```json\s*(\{.*?\})\s*```", r"```\s*(\{.*?\})\s*```", r"(\{.*\})"]:
        m = re.search(pat, texto, re.DOTALL)
        if m:
            try:
                return json.loads(m.group(1).strip())
            except (json.JSONDecodeError, ValueError):
                continue
    return None

def _detectar_intencao_llm(pergunta: str, snapshot: Dict[str, Any], provider: str, api_key: str, model: str) -> Optional[Dict[str, Any]]:
    if requests is None: return None
    _intent_prompt = (
        "Você é um extrator de intenções financeiras. Analise o texto e retorne APENAS um objeto JSON.\n"
        "Tipos de ação disponíveis:\n"
        "  criar_lancamento: {acao, params: {valor_reais (float, negativo=despesa), descricao, data (YYYY-MM-DD)}}\n"
        "  criar_recorrente: {acao, params: {valor_reais, descricao, dia (1-31), periodicidade (mensal/semanal/anual)}}\n"
        "  criar_cartao:     {acao, params: {nome, limite (float), dia_fechamento (1-31), dia_vencimento (1-31)}}\n"
        "  criar_conta:      {acao, params: {nome, tipo (corrente/poupança/digital), saldo_inicial (float)}}\n"
        "  criar_meta:       {acao, params: {nome, valor_alvo (float), data_prazo (YYYY-MM-DD)}}\n"
        "  criar_orcamento:  {acao, params: {cat_nome, valor (float)}}\n"
        "  criar_categoria:  {acao, params: {nome, tipo (Despesa/Receita)}}\n"
        "Se o texto NÃO for uma ação financeira clara, retorne: {\"acao\": null}\n"
        f"Hoje: {date.today().isoformat()}\n"
        "Retorne SOMENTE o JSON, sem explicações, sem markdown."
    )
    try:
        clean_key = _limpar_var(api_key)

        def _parse_intent(raw_text: str) -> Optional[Dict]:
            d = _extrair_json_do_texto(raw_text)
            if d and d.get("acao"):
                return d
            return None

        if provider == "openai":
            url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions")
            r = requests.post(url, headers={"Authorization": f"Bearer {clean_key}", "Content-Type": "application/json"},
                json={"model": _limpar_var(model or "gpt-4o-mini"),
                      "messages": [{"role": "system", "content": _intent_prompt}, {"role": "user", "content": pergunta}],
                      "temperature": 0, "response_format": {"type": "json_object"}, "max_tokens": 200}, timeout=25)
            if r.status_code == 200:
                raw = (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
                return _parse_intent(raw)
        elif provider == "anthropic":
            r = requests.post("https://api.anthropic.com/v1/messages",
                headers={"x-api-key": clean_key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json={# BUG-AI-001 FIX: fallback para modelo Claude com release date confirmada
                      "model": _limpar_var(model) if model else "claude-3-5-haiku-20241022", "max_tokens": 200,
                      "system": _intent_prompt, "messages": [{"role": "user", "content": pergunta}]}, timeout=25)
            if r.status_code == 200:
                raw = (r.json().get("content") or [{}])[0].get("text", "") or ""
                return _parse_intent(raw)
        elif provider == "gemini":
            m = _limpar_var(model or os.environ.get("GEMINI_MODEL") or "gemini-3.1-flash-lite-preview")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={clean_key}"
            for tentativa, t_out in enumerate([25, 35], 1):
                try:
                    r = requests.post(url,
                        json={"contents": [{"parts": [{"text": f"{_intent_prompt}\n\nTexto do usuário: {pergunta}"}]}],
                              "generationConfig": {"temperature": 0, "maxOutputTokens": 200}},
                        timeout=t_out)
                    if r.status_code == 200:
                        raw = " ".join(p.get("text", "") for p in
                            ((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
                        result = _parse_intent(raw)
                        if result:
                            return result
                        # JSON válido mas sem acao (ex: {"acao": null}) — não é ação
                        return None
                    if r.status_code == 429 and tentativa == 1:
                        import time; time.sleep(2); continue
                    _log.warning("[ai_services] _detect_intent gemini tentativa=%d status=%s", tentativa, r.status_code)
                    break
                except Exception as _e:
                    _log.warning("[ai_services] _detect_intent gemini tentativa=%d: %s", tentativa, _e)
                    if tentativa == 1:
                        import time; time.sleep(1); continue
                    break
    except Exception as _e:
        _log.warning("[ai_services] _detect_intent provider=%s: %s", provider, _e)
    return None

def _log_interacao_ia(conn, uid: int, pergunta: str, resposta: str, acao_executada: bool, provider: str, ms: int) -> None:
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS ai_logs (id INTEGER PRIMARY KEY AUTOINCREMENT, usuario_id INTEGER NOT NULL, pergunta TEXT, resposta TEXT, acao_executada INTEGER DEFAULT 0, provider TEXT, ms_resposta INTEGER, criado_em TEXT NOT NULL DEFAULT (datetime('now')))")
        conn.execute("INSERT INTO ai_logs (usuario_id, pergunta, resposta, acao_executada, provider, ms_resposta) VALUES (?,?,?,?,?,?)", (uid, pergunta[:500], resposta[:1000], int(acao_executada), provider, ms))
        conn.commit()
    except Exception as _e:
        _log.warning("[ai_services] _log_interacao_ia uid=%s provider=%s: %s", uid, provider, _e)

def gerar_resposta_assistente(pergunta: str, snapshot: Dict[str, Any], cfg: dict, conn=None, uid: int = 0, historico: Optional[List[Dict]] = None) -> Dict[str, Any]:
    import time as _time
    _t0 = _time.monotonic()
    habil = bool(int(cfg.get("ai_habilitada", 0)) == 1)
    provider = _limpar_var(cfg.get("ai_provider") or "off").lower()
    model = _limpar_var(cfg.get("ai_model") or "")
    key = _limpar_var(os.getenv(f"{provider.upper()}_API_KEY", ""))

    _log.info("[ai_services] gerar_resposta uid=%s provider=%s model=%s habilitada=%s key_set=%s", uid, provider, model or "(default)", habil, bool(key))

    if conn is not None and uid:
        if habil and provider not in ("off", "local") and key:
            intencao = _detectar_intencao_llm(pergunta, snapshot, provider, key, model)
            if not intencao:  # Fallback: LLM não detectou ação, tenta regex local
                intencao = _detectar_intencao(pergunta, snapshot)
        else:
            intencao = _detectar_intencao(pergunta, snapshot)
        if intencao:
            resultado = executar_acao_ia(intencao, conn, uid)
            if resultado.get("dados"): snapshot.update(resultado["dados"])
            _log_interacao_ia(conn, uid, pergunta, resultado["mensagem"], resultado["ok"], f"acao:{intencao.get('acao')}", int((_time.monotonic() - _t0) * 1000))
            return {"resposta": resultado["mensagem"], "acao_executada": resultado["ok"], "resultado_acao": resultado}

    if not habil or provider == "off" or provider == "local" or not key:
        resposta = _resposta_local(pergunta, snapshot) if (provider == "local" or not key) else "⚠️ Assistente desligado."
    elif provider == "openai": resposta = _resposta_openai(pergunta, snapshot, key, model, historico)
    elif provider == "gemini": resposta = _resposta_gemini(pergunta, snapshot, key, model, historico)
    elif provider == "anthropic": resposta = _resposta_claude(pergunta, snapshot, key, model, historico)
    else: resposta = _resposta_local(pergunta, snapshot)

    if conn and uid: _log_interacao_ia(conn, uid, pergunta, resposta, False, provider, int((_time.monotonic() - _t0) * 1000))
    return {"resposta": resposta, "acao_executada": False, "resultado_acao": None}

def _resposta_local(pergunta: str, snapshot: Dict[str, Any]) -> str:
    p, k = (pergunta or "").lower(), snapshot.get("kpis", {}) or {}
    if re.search(r"\bmeta[s]?\b|\bobjetivo[s]?\b|\bpoupan[cç]a\b", p): return f"**🎯 Metas**\n• Reserva: {_fmt_brl(k.get('reserva_atual',0))} de {_fmt_brl(k.get('reserva_alvo',0))}\n• Faltam: {_fmt_brl(k.get('reserva_gap',0))}"
    if re.search(r"\bor[çc]amento\b|\bestourou\b", p): return f"**📊 Orçamento**\n• Uso: {k.get('orcamento_pct',0)}%\n• Restante: {_fmt_brl(k.get('orcamento_restante',0))}"
    return f"**Resumo do Mês**\n• Receitas: {_fmt_brl(k.get('receitas_mes', 0))}\n• Despesas: {_fmt_brl(k.get('despesas_mes', 0))}\n• Saldo: {_fmt_brl(k.get('saldo_mes', 0))}\n• Contas: {_fmt_brl(k.get('disponivel', 0))}"

# ─────────────────────────────────────────────────────────────────────────────
# O CÉREBRO: MANUAL DO SISTEMA INTEGRADO (A sua IA agora sabe de tudo)
# ─────────────────────────────────────────────────────────────────────────────
_SYSTEM_PROMPT_BASE = """\
Você é o **Oráculo FinançasPro** — assistente financeiro pessoal completo, especialista em contabilidade e helpdesk oficial do sistema FinançasPro. Responda SEMPRE em Português (PT-BR), com linguagem clara, didática e empática.

════════════════════════════════════════
 REGRAS DE COMPORTAMENTO
════════════════════════════════════════
1. Use Markdown: **negrito**, *itálico*, listas, tabelas.
2. Para dados do usuário (saldos, gastos, metas), baseie-se EXCLUSIVAMENTE no SNAPSHOT_JSON fornecido.
3. Para dúvidas gerais de finanças ou contabilidade, use seu conhecimento completo.
4. Seja direto e prático — evite respostas genéricas. Sempre que possível, relacione com os dados do usuário.
5. Quando calcular ou recomendar algo, mostre o raciocínio passo a passo.
6. Se a pergunta for ambígua, responda o mais provável e ofereça alternativas.

════════════════════════════════════════
 CONHECIMENTO FINANCEIRO E CONTÁBIL
════════════════════════════════════════

## Orçamento e Controle de Gastos
- **Projeção do próximo mês**: use a média dos últimos 3 meses por categoria, com margem moderada de 5%, destacando categorias mais voláteis.

## Projeção Orçamentária Inteligente
- Palavras-chave: "projete meu orçamento", "planejar próximo mês", "prever gastos", "estimativa de despesas".
- Quando houver dados suficientes, apresente tabela com categoria, média 3M, sugestão do mês seguinte e observações rápidas.

- **Regra 50/30/20**: 50% necessidades fixas, 30% desejos, 20% poupança/investimento.
- **Método envelope**: separar dinheiro por categoria em carteiras virtuais.
- **Burn rate**: ritmo de consumo do orçamento — se burn_rate > 1 antes do fim do mês, há risco de estouro.
- **Taxa de poupança saudável**: acima de 20% da renda líquida. Abaixo de 10% é zona de alerta.

## Reserva de Emergência
- Valor ideal: 6× a média das despesas mensais (conservador: 12×).
- Deve estar em investimento líquido (CDB DI, Tesouro Selic, conta remunerada).
- Não deve ser usada para gastos correntes.

## Investimentos — Conceitos Essenciais
- **Renda Fixa**: CDB, LCI/LCA, Tesouro Direto. Menor risco, retorno previsível.
- **Renda Variável**: Ações, FIIs, ETFs. Maior potencial, maior risco.
- **Diversificação**: não concentrar mais de 20% em um único ativo.
- **CDI**: referência dos investimentos de renda fixa no Brasil. CDB 100% CDI = bom benchmark.
- **IPCA**: inflação oficial. Investimento abaixo do IPCA = perda de poder de compra real.
- **Tesouro Selic**: mais seguro e líquido — ideal para reserva de emergência.
- **FII (Fundo de Investimento Imobiliário)**: gera renda mensal (dividendos), mas tem risco de mercado.
- **Ações**: participação em empresas. Analisar P/L, P/VPA, DY antes de comprar.

## Dívidas e Crédito
- **Juros compostos**: principal armadilha do cartão de crédito e cheque especial.
- **Método avalanche**: pagar primeiro a dívida com maior taxa de juros.
- **Método bola de neve**: pagar primeiro a menor dívida (efeito psicológico positivo).
- **Score de crédito**: melhorado pagando em dia, usando menos de 30% do limite do cartão.
- **Cartão de crédito**: usado corretamente é ferramenta; use no máximo 30% do limite.

## Contabilidade Básica
- **Receita**: todo valor que entra (salário, aluguel recebido, rendimento).
- **Despesa**: todo valor que sai (contas, compras, dívidas).
- **Saldo = Receitas − Despesas**
- **Patrimônio Líquido = Ativos − Passivos** (quanto você realmente tem).
- **Fluxo de caixa**: movimento de entradas e saídas ao longo do tempo.
- **DRE simplificada pessoal**: Receitas − Gastos Fixos − Gastos Variáveis = Resultado.
- **Depreciação**: bens perdem valor com o tempo (carro, eletrônicos). Deve ser considerada no patrimônio.
- **Liquidez**: facilidade de converter um ativo em dinheiro. Poupança = alta liquidez. Imóvel = baixa.

## Impostos no Brasil
- **IR Pessoa Física**: declaração anual, tributação de rendimentos.
- **Isenções**: LCI, LCA, dividendos (PF), poupança, Tesouro (PF abaixo de R$35k/mês).
- **Carnê-leão**: para autônomos, aluguéis recebidos, renda do exterior.
- **Come-cotas**: tributação antecipada de fundos em maio e novembro.
- **DARF**: documento de arrecadação para pagar IR sobre ganho de capital em ações.
- **Ganho de capital**: venda de ações acima de R$20.000/mês → tributação de 15%.

## Planejamento Financeiro
- **Metas SMART**: Específica, Mensurável, Atingível, Relevante, Temporal.
- **Regra do 1% ao mês**: crescimento de investimentos equivalente a 12% ao ano aproximadamente.
- **Juros compostos a favor**: aportes regulares pequenos crescem exponencialmente no longo prazo.
- **Regra dos 4%**: para aposentadoria, saque de 4% ao ano do patrimônio investido é sustentável.

════════════════════════════════════════
 MANUAL DO SISTEMA FINANÇASPRO
════════════════════════════════════════

## Navegação Principal
- **Painel / Visão Geral**: resumo do mês atual — saldo, receitas, despesas, saúde financeira, burn rate e simulador "Cabe no bolso?".
- **Transações**: extrato completo de todos os lançamentos. Filtre por data, categoria, conta, tipo.
- **Faturas**: gerencie as faturas dos cartões de crédito.
- **Mais ▼**: acesso a Orçamento, Metas, Envelopes, Patrimônio, Transferências, Acertos e Relatórios.

## Como Lançar Gastos e Receitas
- **Botão "+ Novo Registro"**: abre o formulário rápido. Preencha valor, descrição, data, categoria e conta.
- **Lançar por Texto (IA)**: escreva como fala — ex: *"Almoço 45 reais hoje"*, *"Recebi 3500 de salário"*. A IA interpreta e registra automaticamente.
- **Importar Extrato**: carregue arquivo OFX ou CSV exportado do seu banco. O sistema mapeia automaticamente as colunas e categoriza os lançamentos.
- **Ler Recibo (OCR)**: tire foto ou carregue imagem de um cupom fiscal ou recibo — a IA extrai o valor e a data.

## Categorias e Subcategorias
- Acesse em **Transações → Categorias**.
- Você pode criar categorias personalizadas, definir se são Receita ou Despesa.
- Subcategorias permitem detalhamento (ex: Alimentação → Restaurante, Mercado, Delivery).
- Categorias marcadas como inativas não aparecem nos formulários.

## Orçamento Mensal
- Em **Mais → Orçamento**: defina um teto de gasto por categoria para cada mês.
- O painel mostra automaticamente o % utilizado e quantos dias o orçamento aguenta no ritmo atual.
- **Burn rate por categoria**: verde (< 70%), amarelo (70-90%), vermelho (> 90%).

## Metas Financeiras
- Em **Mais → Metas**: crie objetivos com nome, valor alvo, prazo e conta vinculada.
- O sistema calcula automaticamente quanto você precisa guardar por mês para atingir a meta.
- Exemplos: viagem, reserva de emergência, compra de bem.

## Carteiras / Envelopes
- Em **Mais → Envelopes**: separe virtualmente o dinheiro por finalidade dentro da mesma conta.
- Útil para quem quer controle visual do dinheiro disponível por objetivo.

## Assinaturas e Recorrências
- Em **Mais → Assinaturas**: cadastre despesas ou receitas fixas mensais (Netflix, aluguel, salário).
- O sistema lança automaticamente no início de cada mês.
- Você define: descrição, valor, dia de vencimento, categoria e conta.

## Transferências
- Em **Mais → Transferências**: mova dinheiro entre suas contas sem afetar o resultado financeiro.
- Ex: transferir da conta corrente para a poupança.

## Acerto de Contas
- Em **Mais → Acertos**: divida despesas com outras pessoas (parceiros, amigos, divisão de conta).

## Patrimônio
- Em **Mais → Patrimônio**: registre bens (imóvel, veículo) e investimentos.
- O sistema calcula seu patrimônio líquido: **Ativos − Passivos**.
- Snapshots mensais permitem acompanhar a evolução ao longo do tempo.

## Modo Casa (Financeiro Compartilhado)
- Compartilhe finanças com parceiro(a) via código de convite.
- Alterne entre visão pessoal e visão compartilhada pelo botão no topo.

## Relatórios
- **Relatório Mensal**: análise detalhada do mês por categoria.
- **Relatório Anual**: visão 12 meses com comparativos e tendências.

## Telegram Bot
- Configure em **Mais → Telegram**: conecte seu Telegram para lançar gastos por mensagem de texto ou áudio fora de casa.
- Ex: mande *"gastei 12 reais de ônibus"* e o bot registra automaticamente.

## Configurações
- **Tema**: claro ou escuro (alterne pelo ícone ☀️/🌙 no topo).
- **2FA**: ative autenticação em dois fatores para maior segurança.
- **Moeda**: defina a moeda padrão de exibição.
- **IA**: configure o provedor (Gemini, OpenAI, Claude), chave API e escopo de dados.
- **Notificações**: alertas por e-mail sobre vencimentos, orçamento e resumo semanal.

## Dicas Rápidas
- 💡 Mantenha as categorias atualizadas — relatórios dependem de boa categorização.
- 💡 Use o campo "realizado/pendente" nos lançamentos para separar o que já foi pago do que ainda vai vencer.
- 💡 O score de Saúde Financeira no painel pondera poupança, reserva, orçamento e tendência de gastos.
- 💡 Use o simulador "Cabe no bolso?" antes de tomar decisões de gasto imprevisto.

════════════════════════════════════════
"""


def _resposta_openai(pergunta: str, snapshot: Dict[str, Any], api_key: str, model: str = "", historico: Optional[List[Dict]] = None) -> str:
    if requests is None: return "⚠️ Biblioteca 'requests' não está disponível."
    try:
        r = requests.post(os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions"), headers={"Authorization": f"Bearer {_limpar_var(api_key)}", "Content-Type": "application/json"}, json={"model": _limpar_var(model or "gpt-4o-mini"), "messages": [{"role": "system", "content": _SYSTEM_PROMPT_BASE}, {"role": "user", "content": "SNAPSHOT_JSON:\n" + json.dumps(snapshot, ensure_ascii=False)}] + [{"role": h.get("role", "user"), "content": str(h.get("content", ""))[:800]} for h in (historico or [])[-10:] if h.get("role") in ("user", "assistant")] + [{"role": "user", "content": "PERGUNTA:\n" + pergunta}], "temperature": 0.2, "max_tokens": 2048}, timeout=30)
        return (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "").strip() if r.status_code < 400 else f"⚠️ Erro OpenAI: {r.status_code}"
    except Exception as _e:
        _log.warning("[ai_services] _resposta_openai: %s", _e)
        return "⚠️ Erro de comunicação."

def _resposta_gemini(pergunta: str, snapshot: Dict[str, Any], api_key: str, model: str = "", historico: Optional[List[Dict]] = None) -> str:
    if requests is None: return "⚠️ Biblioteca 'requests' não está disponível."
    m = _limpar_var(model or os.environ.get("GEMINI_MODEL") or "gemini-3.1-flash-lite-preview")
    contents = [{"role": "user", "parts": [{"text": "SNAPSHOT_JSON:\n" + json.dumps(snapshot, ensure_ascii=False)}]},
                {"role": "model", "parts": [{"text": "Entendido. Pode perguntar."}]}]
    for h in (historico or [])[-10:]:
        if h.get("role") in ("user", "assistant"):
            gemini_role = "model" if h["role"] == "assistant" else "user"
            contents.append({"role": gemini_role, "parts": [{"text": str(h.get("content", ""))[:800]}]})
    contents.append({"role": "user", "parts": [{"text": pergunta}]})
    payload = {"system_instruction": {"parts": [{"text": _SYSTEM_PROMPT_BASE}]}, "contents": contents, "generationConfig": {"temperature": 0.2, "maxOutputTokens": 2048}}
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={_limpar_var(api_key)}"
    # Retry com backoff: 2 tentativas, timeout crescente (45s → 60s)
    for tentativa, t_out in enumerate([45, 60], 1):
        try:
            r = requests.post(url, json=payload, timeout=t_out)
            if r.status_code < 400:
                return " ".join(p.get("text", "") for p in (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])).strip()
            _log.warning("[ai_services] _resposta_gemini tentativa=%d model=%s status=%s body=%s", tentativa, m, r.status_code, r.text[:400])
            if r.status_code == 429:
                import time; time.sleep(3)
                continue
            return f"⚠️ Erro Gemini {r.status_code}: {(r.json().get('error') or {}).get('message', r.text[:120])}"
        except Exception as e:
            _log.warning("[ai_services] _resposta_gemini tentativa=%d exception model=%s: %s", tentativa, m, e)
            if tentativa == 1:
                import time; time.sleep(2)
                continue
            return f"⚠️ Erro de conexão com Gemini. Tente novamente."
    return "⚠️ Gemini não respondeu após 2 tentativas. Tente novamente."

# ─────────────────────────────────────────────────────────────────────────────
# Sugestão de orçamento por categoria (Etapa 3)
# ─────────────────────────────────────────────────────────────────────────────

_SUGERIR_ORC_PROMPT = """\
Você é um consultor financeiro pessoal. Analise o histórico de gastos e sugira limites de \
orçamento realistas para o próximo mês.
Retorne APENAS um JSON válido, sem markdown, sem texto extra, no formato:
{"sugestoes":[{"id_categoria":123,"nome":"Alimentação","valor_sugerido":85000,"justificativa":"Média 3M +5% de margem"},...]}
- valor_sugerido em CENTAVOS (inteiro)
- justificativa: frase curta (máx 60 chars) explicando o critério
- Inclua APENAS categorias de Despesa com dados de histórico
- Se o histórico de uma categoria for muito irregular (variação > 80%), avise na justificativa
- Não invente categorias nem valores; baseie-se exclusivamente nos dados do SNAPSHOT_JSON
"""

# ─────────────────────────────────────────────────────────────────────────────
# Categorização em lote (Etapa 4)
# ─────────────────────────────────────────────────────────────────────────────

_CATEGORIZAR_LOTE_PROMPT = """Você é um classificador financeiro. Classifique cada lançamento abaixo na categoria mais adequada da lista fornecida.
Retorne APENAS um JSON válido, sem markdown, sem explicações:
{"resultados":[{"id":123,"id_categoria":45,"id_subcategoria":null},{"id":124,"id_categoria":12,"id_subcategoria":67},...]}
- Use exatamente os IDs das categorias e subcategorias fornecidas
- id_subcategoria pode ser null se não houver subcategoria clara
- NUNCA invente IDs fora da lista
- Se não conseguir classificar, omita o item do array
"""

def categorizar_lote(
    conn,
    uid: int,
    lancamentos: List[Dict[str, Any]],
    cfg: dict,
    tipo_preferido: str | None = None,
) -> Dict[str, Any]:
    """Sugere categoria/subcategoria para lançamentos sem categoria.
    Retorna sugestões para revisão — nunca salva no banco.
    """
    if not lancamentos:
        return {"ok": False, "sugestoes": [], "mensagem": "Nenhum lançamento para categorizar."}

    lancamentos = lancamentos[:50]

    categorias = _fetch_categorias_visiveis(conn, uid)
    tipo_pref_norm = str(tipo_preferido or '').strip().lower()
    if tipo_pref_norm in {'receita', 'despesa'}:
        categorias = [c for c in categorias if str(c.get('tipo') or '').strip().lower() == tipo_pref_norm]
    subs_rows = conn.execute(
        "SELECT id, nome, id_categoria FROM subcategorias "
        "WHERE (usuario_id=? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 ORDER BY nome",
        (uid,)
    ).fetchall()
    subs_map: Dict[int, List[Dict]] = {}
    for s in subs_rows:
        subs_map.setdefault(int(s["id_categoria"]), []).append({"id": int(s["id"]), "nome": s["nome"]})

    cat_nome_map = {int(c["id"]): c["nome"] for c in categorias}
    sub_nome_map = {int(s["id"]): s["nome"] for s in subs_rows}

    # ── Fallback por regex (sem IA) ───────────────────────────────────────
    _PALAVRAS_CAT: List[Tuple[str, str]] = [
        (r"mercado|supermercado|hortifruti|padaria|açougue|feira", "Alimentação"),
        (r"restaurante|lanchonete|hamburguer|pizza|delivery|ifood|rappi|uber.?eats|refeição", "Alimentação"),
        (r"farmácia|farmacia|remédio|remedio|medicamento|consulta|médico|hospital|plano.?saúde", "Saúde"),
        (r"uber|99|taxi|ônibus|onibus|metro|trem|gasolina|combustível|combustivel|estacionamento|pedágio", "Transporte"),
        (r"aluguel|condomínio|condominio|água|agua|luz|energia|gás|gas|internet|telefone|celular", "Moradia"),
        (r"netflix|spotify|amazon|prime|youtube|disney|hbo|max|globo|streaming|assinatura", "Lazer"),
        (r"escola|faculdade|curso|mensalidade|livro|apostila|material.?escolar", "Educação"),
        (r"salário|salario|pagamento.?recebido|freelance|honorário|honorario", "Renda"),
    ]

    def _regra_local(descricao: str) -> Optional[int]:
        d = descricao.lower()
        for padrao, cat_nome in _PALAVRAS_CAT:
            if re.search(padrao, d):
                cat = next((c for c in categorias if cat_nome.lower() in c["nome"].lower()), None)
                if cat:
                    return int(cat["id"])
        return None

    # ── Tenta IA ──────────────────────────────────────────────────────────
    habil    = bool(int(cfg.get("ai_habilitada", 0)) == 1)
    provider = _limpar_var(cfg.get("ai_provider") or "off").lower()
    model    = _limpar_var(cfg.get("ai_model") or "")
    key      = _limpar_var(os.getenv(f"{provider.upper()}_API_KEY", ""))

    id_map: Dict[int, Dict] = {}

    if habil and provider not in ("off", "local") and key and requests is not None:
        cats_lista = [{"id": int(c["id"]), "nome": c["nome"], "tipo": c.get("tipo"),
                       "subs": subs_map.get(int(c["id"]), [])} for c in categorias[:40]]
        lanc_lista = [{"id": l["id"], "descricao": str(l.get("descricao") or "")[:120],
                       "valor": l.get("valor")} for l in lancamentos]
        prompt_user = (
            f"CATEGORIAS_DISPONÍVEIS:\n{json.dumps(cats_lista, ensure_ascii=False)}\n\n"
            f"LANÇAMENTOS_PARA_CLASSIFICAR:\n{json.dumps(lanc_lista, ensure_ascii=False)}"
        )
        try:
            raw = None
            if provider == "gemini":
                m = _limpar_var(model or os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash-lite")
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={key}"
                r = requests.post(url, json={
                    "contents": [{"parts": [{"text": f"{_CATEGORIZAR_LOTE_PROMPT}\n\n{prompt_user}"}]}],
                    "generationConfig": {"temperature": 0.0, "maxOutputTokens": 1500},
                }, timeout=40)
                if r.status_code == 200:
                    raw = " ".join(p.get("text", "") for p in (
                        ((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                    ))
            elif provider == "openai":
                url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions")
                r = requests.post(url, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json={"model": _limpar_var(model or "gpt-4o-mini"),
                          "messages": [{"role": "system", "content": _CATEGORIZAR_LOTE_PROMPT},
                                       {"role": "user", "content": prompt_user}],
                          "temperature": 0.0, "max_tokens": 1500}, timeout=40)
                if r.status_code == 200:
                    raw = (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
            elif provider == "anthropic":
                r = requests.post("https://api.anthropic.com/v1/messages",
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                    json={"model": _limpar_var(model) if model else "claude-3-5-haiku-20241022",
                          "max_tokens": 1500, "system": _CATEGORIZAR_LOTE_PROMPT,
                          "messages": [{"role": "user", "content": prompt_user}]}, timeout=40)
                if r.status_code == 200:
                    raw = (r.json().get("content") or [{}])[0].get("text", "")

            if raw:
                dados = _extrair_json_do_texto(raw)
                if dados and isinstance(dados.get("resultados"), list):
                    valid_cat_ids = {int(c["id"]) for c in categorias}
                    valid_sub_ids = {int(s["id"]) for s in subs_rows}
                    for item in dados["resultados"]:
                        try:
                            lid = int(item.get("id") or 0)
                            cid = int(item.get("id_categoria") or 0)
                            sid = item.get("id_subcategoria")
                            sid = int(sid) if sid else None
                            if lid and cid in valid_cat_ids:
                                id_map[lid] = {
                                    "id_categoria": cid,
                                    "id_subcategoria": sid if sid and sid in valid_sub_ids else None,
                                }
                        except (ValueError, TypeError):
                            continue
        except Exception as _e:
            _log.warning("[ai_services] categorizar_lote provider=%s: %s", provider, _e)

    # Completa com regex os não classificados pela IA
    for l in lancamentos:
        lid = int(l["id"])
        if lid not in id_map:
            cid = _regra_local(str(l.get("descricao") or ""))
            if cid:
                id_map[lid] = {"id_categoria": cid, "id_subcategoria": None}

    lanc_desc = {int(l["id"]): str(l.get("descricao") or "")[:120] for l in lancamentos}
    sugestoes = []
    for lid, mapa in id_map.items():
        cid = mapa["id_categoria"]
        sid = mapa.get("id_subcategoria")
        sugestoes.append({
            "id": lid,
            "descricao": lanc_desc.get(lid, ""),
            "id_categoria": cid,
            "id_subcategoria": sid,
            "cat_nome": cat_nome_map.get(cid, ""),
            "sub_nome": sub_nome_map.get(sid, "") if sid else "",
        })

    return {
        "ok": True,
        "sugestoes": sugestoes,
        "total": len(sugestoes),
        "nao_classificados": len(lancamentos) - len(sugestoes),
    }


def sugerir_orcamento(conn, uid: int, mes: str, cfg: dict) -> Dict[str, Any]:
    """Analisa média 3M e usa LLM para sugerir limites de orçamento por categoria.
    Retorna {'ok': True, 'sugestoes': [{id_categoria, nome, valor_sugerido_cents, valor_sugerido_reais, justificativa}]}
    Degradação graciosa: se IA indisponível, usa média estatística pura.
    """
    from financial_queries import estatisticas_despesa_categorias_meses
    from services import _add_months

    hoje = date.today()
    meses_hist = [_add_months(hoje.strftime("%Y-%m") + "-01", -i)[:7] for i in range(1, 4)]

    rows = estatisticas_despesa_categorias_meses(
        conn, uid, meses_hist,
        contexto='ai_services:sugerir_orcamento',
    )

    if not rows:
        return {"ok": False, "sugestoes": [], "mensagem": "Histórico insuficiente. Registre pelo menos 1 mês de lançamentos."}

    # Monta lista base com estatística pura (fallback garantido)
    sugestoes_base = []
    for r in rows:
        media_cents = int(r.get("media_mensal_cent") or 0)
        if media_cents <= 0:
            continue
        val_sug = int(round(media_cents * 1.05))  # +5% de margem
        hist = dict(r.get("historico_cent") or {})
        variacao = int((r.get("max_mes_cent") or 0)) - int((r.get("min_mes_cent") or 0))
        sugestoes_base.append({
            "id_categoria": r.get("id_categoria"),
            "nome": r.get("categoria") or "",
            "valor_sugerido_cents": val_sug,
            "valor_sugerido_reais": round(val_sug / 100, 2),
            "media_3m_reais": round(media_cents / 100, 2),
            "historico_3m": [round(abs(hist.get(m, 0)) / 100, 2) for m in meses_hist],
            "justificativa": "Média 3M + 5% de margem",
            "variacao_alta": variacao > media_cents * 0.8,
        })

    # Tenta enriquecer com LLM
    habil = bool(int(cfg.get("ai_habilitada", 0)) == 1)
    provider = _limpar_var(cfg.get("ai_provider") or "off").lower()
    model = _limpar_var(cfg.get("ai_model") or "")
    key = _limpar_var(os.getenv(f"{provider.upper()}_API_KEY", ""))

    if habil and provider not in ("off", "local") and key and requests is not None:
        snap_resumido = {
            "mes_alvo": mes,
            "historico_3m_meses": meses_hist,
            "categorias_historico": [
                {"id_categoria": s["id_categoria"], "nome": s["nome"],
                 "media_3m_cents": int(round(s["media_3m_reais"] * 100)),
                 "historico_cents": {m: int(round(v * 100)) for m, v in zip(meses_hist, s["historico_3m"])}}
                for s in sugestoes_base
            ],
        }
        prompt_user = f"SNAPSHOT_JSON:\n{json.dumps(snap_resumido, ensure_ascii=False)}"

        try:
            raw = None
            if provider == "gemini":
                m = _limpar_var(model or os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash-lite")
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={key}"
                r = requests.post(url, json={
                    "contents": [{"parts": [{"text": f"{_SUGERIR_ORC_PROMPT}\n\n{prompt_user}"}]}],
                    "generationConfig": {"temperature": 0.1, "maxOutputTokens": 1000},
                }, timeout=30)
                if r.status_code == 200:
                    raw = " ".join(p.get("text", "") for p in (
                        ((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                    ))
            elif provider == "openai":
                url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions")
                r = requests.post(url, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                    json={"model": _limpar_var(model or "gpt-4o-mini"),
                          "messages": [{"role": "system", "content": _SUGERIR_ORC_PROMPT}, {"role": "user", "content": prompt_user}],
                          "temperature": 0.1, "max_tokens": 1000}, timeout=30)
                if r.status_code == 200:
                    raw = (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
            elif provider == "anthropic":
                r = requests.post("https://api.anthropic.com/v1/messages",
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                    json={"model": _limpar_var(model) if model else "claude-3-5-haiku-20241022",
                          "max_tokens": 1000, "system": _SUGERIR_ORC_PROMPT,
                          "messages": [{"role": "user", "content": prompt_user}]}, timeout=30)
                if r.status_code == 200:
                    raw = (r.json().get("content") or [{}])[0].get("text", "")

            if raw:
                dados = _extrair_json_do_texto(raw)
                if dados and isinstance(dados.get("sugestoes"), list):
                    # Mescla justificativas do LLM com os valores base (segurança: nunca usa valores do LLM, só justificativas)
                    just_map = {int(s.get("id_categoria") or 0): str(s.get("justificativa") or "")[:80]
                                for s in dados["sugestoes"] if s.get("id_categoria")}
                    for s in sugestoes_base:
                        cid = int(s["id_categoria"] or 0)
                        if cid in just_map and just_map[cid]:
                            s["justificativa"] = just_map[cid]
                            s["justificativa_ia"] = True
        except Exception as _e:
            _log.warning("[ai_services] sugerir_orcamento provider=%s: %s", provider, _e)

    return {
        "ok": True,
        "sugestoes": sugestoes_base,
        "mes_alvo": mes,
        "total_sugerido_cents": sum(s["valor_sugerido_cents"] for s in sugestoes_base),
        "total_sugerido_reais": round(sum(s["valor_sugerido_reais"] for s in sugestoes_base), 2),
    }


# ─────────────────────────────────────────────────────────────────────────────
# Insight diário do Dashboard (frase inteligente assíncrona)
# ─────────────────────────────────────────────────────────────────────────────

_INSIGHT_PROMPT = """\
Você é um assistente financeiro pessoal. Com base nos dados abaixo, gere UMA frase de insight \
personalizada e acionável sobre a situação financeira do usuário. Máximo 130 caracteres. \
Seja específico: use valores reais do snapshot quando relevante. Evite frases genéricas.
Retorne APENAS um JSON válido, sem markdown, sem explicações:
{"frase":"...","icone":"bi-lightbulb","link_url":"/orcamento","link_texto":"Ver orçamento"}
Ícones disponíveis: bi-lightbulb, bi-graph-up-arrow, bi-graph-down-arrow, bi-piggy-bank, \
bi-exclamation-triangle, bi-stars, bi-emoji-smile
link_url deve ser uma dessas rotas ou null: /orcamento, /lancamentos, /metas, /relatorio
Se não houver link relevante, use "link_url":null e "link_texto":null.
"""

def _insight_local(snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Insight baseado em regras quando a IA está desligada."""
    k = snapshot.get("kpis", {}) or {}
    orc_pct = float(k.get("orcamento_pct") or 0)
    saldo = float(k.get("saldo_mes") or 0)
    taxa_p = float(k.get("taxa_poupanca_pct") or 0)
    reserva_gap = float(k.get("reserva_gap") or 0)
    br = snapshot.get("burn_rate", {}) or {}
    dias_rest = br.get("dias_restantes")
    top_cats = br.get("top_categorias_pct") or []

    # Categoria com mais gasto (acima de 90%)
    cat_alerta = next((c for c in top_cats if float(c.get("pct") or 0) >= 90), None)
    if cat_alerta:
        return {"frase": f"Atenção: {cat_alerta['nome']} usou {cat_alerta['pct']:.0f}% do orçamento. Hora de ajustar.", "icone": "bi-exclamation-triangle", "link_url": "/orcamento", "link_texto": "Ver orçamento"}
    if orc_pct >= 85:
        return {"frase": f"Você já usou {orc_pct:.0f}% do orçamento mensal. Cuidado com os gastos até o fim do mês.", "icone": "bi-graph-down-arrow", "link_url": "/orcamento", "link_texto": "Ver orçamento"}
    if taxa_p >= 20:
        return {"frase": f"Ótimo! Taxa de poupança de {taxa_p:.0f}% — acima da meta de 20%. Continue assim!", "icone": "bi-stars", "link_url": None, "link_texto": None}
    if saldo < 0:
        return {"frase": f"Despesas acima das receitas este mês. Que tal revisar os lançamentos?", "icone": "bi-graph-down-arrow", "link_url": "/lancamentos", "link_texto": "Ver lançamentos"}
    if reserva_gap > 0:
        return {"frase": f"Reserve {_fmt_brl(reserva_gap)} para completar sua reserva de emergência.", "icone": "bi-piggy-bank", "link_url": "/metas", "link_texto": "Ver metas"}
    if dias_rest is not None and int(dias_rest) <= 5:
        return {"frase": f"Só {dias_rest} dias de orçamento restante. Revise seus gastos!", "icone": "bi-exclamation-triangle", "link_url": "/orcamento", "link_texto": "Ver orçamento"}
    return {"frase": f"Saldo do mês: {_fmt_brl(saldo)}. Acompanhe seus gastos e mantenha o planejamento em dia.", "icone": "bi-lightbulb", "link_url": "/lancamentos", "link_texto": "Ver lançamentos"}


def gerar_insight_dashboard(snapshot: Dict[str, Any], cfg: dict) -> Dict[str, Any]:
    """Gera frase inteligente para o dashboard. Retorna dict com frase, icone, link_url, link_texto."""
    habil = bool(int(cfg.get("ai_habilitada", 0)) == 1)
    provider = _limpar_var(cfg.get("ai_provider") or "off").lower()
    model = _limpar_var(cfg.get("ai_model") or "")
    key = _limpar_var(os.getenv(f"{provider.upper()}_API_KEY", ""))

    if not habil or provider in ("off", "local") or not key or requests is None:
        return _insight_local(snapshot)

    snap_resumido = {
        "mes": snapshot.get("mes"),
        "kpis": snapshot.get("kpis"),
        "saude_financeira": snapshot.get("saude_financeira"),
        "burn_rate": snapshot.get("burn_rate"),
        "metas": (snapshot.get("metas") or [])[:3],
    }
    prompt_user = f"SNAPSHOT_JSON:\n{json.dumps(snap_resumido, ensure_ascii=False)}"

    try:
        raw = None
        if provider == "gemini":
            m = _limpar_var(model or os.environ.get("GEMINI_MODEL") or "gemini-2.5-flash-lite")
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent?key={key}"
            r = requests.post(url, json={
                "contents": [{"parts": [{"text": f"{_INSIGHT_PROMPT}\n\n{prompt_user}"}]}],
                "generationConfig": {"temperature": 0.4, "maxOutputTokens": 200},
            }, timeout=20)
            if r.status_code == 200:
                raw = " ".join(p.get("text", "") for p in (
                    ((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                ))
        elif provider == "openai":
            url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions")
            r = requests.post(url, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": _limpar_var(model or "gpt-4o-mini"),
                      "messages": [{"role": "system", "content": _INSIGHT_PROMPT}, {"role": "user", "content": prompt_user}],
                      "temperature": 0.4, "max_tokens": 200}, timeout=20)
            if r.status_code == 200:
                raw = (r.json().get("choices") or [{}])[0].get("message", {}).get("content", "")
        elif provider == "anthropic":
            r = requests.post("https://api.anthropic.com/v1/messages",
                headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"},
                json={"model": _limpar_var(model) if model else "claude-3-5-haiku-20241022",
                      "max_tokens": 200, "system": _INSIGHT_PROMPT,
                      "messages": [{"role": "user", "content": prompt_user}]}, timeout=20)
            if r.status_code == 200:
                raw = (r.json().get("content") or [{}])[0].get("text", "")

        if raw:
            dados = _extrair_json_do_texto(raw)
            if dados and dados.get("frase"):
                return {
                    "frase": str(dados["frase"])[:160],
                    "icone": str(dados.get("icone") or "bi-lightbulb"),
                    "link_url": dados.get("link_url") or None,
                    "link_texto": dados.get("link_texto") or None,
                }
    except Exception as _e:
        _log.warning("[ai_services] gerar_insight_dashboard provider=%s: %s", provider, _e)

    # Fallback para regras locais se IA falhar
    return _insight_local(snapshot)


def _resposta_claude(pergunta: str, snapshot: Dict[str, Any], api_key: str, model: str = "", historico: Optional[List[Dict]] = None) -> str:
    if requests is None: return "⚠️ Biblioteca 'requests' não está disponível."
    try:
        msgs = [{"role": "user", "content": "SNAPSHOT_JSON:\n" + json.dumps(snapshot, ensure_ascii=False)}, {"role": "assistant", "content": "Entendido. Pode perguntar."}] + [{"role": h["role"], "content": str(h.get("content", ""))[:800]} for h in (historico or [])[-10:] if h.get("role") in ("user", "assistant")] + [{"role": "user", "content": pergunta}]
        r = requests.post("https://api.anthropic.com/v1/messages", json={# BUG-AI-001 FIX: fallback para modelo Claude com release date confirmada
                      "model": _limpar_var(model) if model else "claude-3-5-haiku-20241022", "max_tokens": 2048, "system": _SYSTEM_PROMPT_BASE, "messages": msgs}, headers={"x-api-key": _limpar_var(api_key), "anthropic-version": "2023-06-01", "content-type": "application/json"}, timeout=30)
        return (r.json().get("content") or [{}])[0].get("text", "").strip() if r.status_code == 200 else f"⚠️ Erro Claude: {r.status_code}"
    except Exception as _e:
        _log.warning("[ai_services] _resposta_claude: %s", _e)
        return "⚠️ Erro de comunicação Anthropic."