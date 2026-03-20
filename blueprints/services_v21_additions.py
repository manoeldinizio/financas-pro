# services_v21_additions.py  (v23/v24 Inovado)
# Este arquivo contém TODAS as novas funções do patch, incluindo Inovações Preditivas.
# Ele é importado pelo services.py e pelos blueprints.

from __future__ import annotations

import statistics
import re as _re
import logging
_log = logging.getLogger(__name__)
import calendar as _cal
import urllib.request
import json as _json
import hashlib as _hashlib
import unicodedata as _unicodedata
from datetime import date as _date
from typing import Any, Optional

log = logging.getLogger(__name__)


# =============================================================================
# FASE 1 — ORÇAMENTO INTELIGENTE (COM SAZONALIDADE)
# =============================================================================

def orcamento_preditivo_ponderado(conn, uid: int, mes_alvo: str) -> dict:
    """
    Sugere valores de orçamento para o mês alvo usando média ponderada dos
    últimos 3 meses + O mesmo mês do ano anterior (Sazonalidade).
    Ignora gastos atípicos (outliers > 2× mediana).
    Retorna: {id_categoria: valor_sugerido_centavos, ...}
    """
    from services import _add_months

    # 🚀 NOVIDADE: Adicionado peso para o mesmo mês do ano anterior (Sazonalidade)
    pesos = [3, 2, 1, 1.5]  # mês -1, -2, -3, e mês -12 (sazonal)
    
    meses_recentes = [_add_months(mes_alvo + "-01", -i)[:7] for i in range(1, 4)]
    mes_ano_passado = _add_months(mes_alvo + "-01", -12)[:7]
    meses_busca = meses_recentes + [mes_ano_passado]

    # Prepara os placeholders para a query dinâmica
    placeholders = ", ".join(["?"] * len(meses_busca))

    rows = conn.execute(
        f"""SELECT id_categoria,
                  strftime('%Y-%m', COALESCE(data_pagamento, data_competencia)) AS ym,
                  SUM(valor) AS total
           FROM lancamentos
           WHERE usuario_id = ?
             AND valor < 0
             AND COALESCE(realizado, 'SIM') = 'SIM'
             AND strftime('%Y-%m', COALESCE(data_pagamento, data_competencia)) IN ({placeholders})
           GROUP BY id_categoria, ym""",
        (uid, *meses_busca)
    ).fetchall()

    por_cat: dict = {}
    for r in rows:
        cid = r["id_categoria"]
        if cid is None:
            continue
        ym = r["ym"]
        v = abs(int(r["total"] or 0))
        por_cat.setdefault(cid, {})[ym] = v

    sugestoes = {}
    for cid, gastos in por_cat.items():
        vals = [gastos.get(m, 0) for m in meses_busca]
        vals_nz = [v for v in vals if v > 0]
        
        if len(vals_nz) >= 2:
            med = statistics.median(vals_nz)
            vals_filtrados = [v if v <= 2 * med else 0 for v in vals]
        else:
            vals_filtrados = vals

        numerador = sum(v * p for v, p in zip(vals_filtrados, pesos))
        denominador = sum(p for v, p in zip(vals_filtrados, pesos) if v > 0)
        
        if denominador > 0:
            sugestoes[cid] = int(numerador / denominador)

    return sugestoes


def burn_rate_info(conn, uid: int, mes: str, casa_id=None) -> dict:
    """
    Calcula burn rate diário do mês atual para o dashboard (Termômetro de Gasto).
    Retorna dict com categorias de despesa, progresso, limite diário e previsão de esgotamento.
    """
    hoje = _date.today()
    ano, mes_num = int(mes[:4]), int(mes[5:7])
    dias_no_mes = _cal.monthrange(ano, mes_num)[1]

    if hoje.year == ano and hoje.month == mes_num:
        dia_atual = hoje.day
    else:
        dia_atual = dias_no_mes

    dias_restantes = max(1, dias_no_mes - dia_atual)

    where_casa = ""
    params_extra = []
    if casa_id:
        where_casa = " AND (l.casa_id = ? OR l.compartilhada = 1)"
        params_extra = [str(casa_id)]

    rows = conn.execute(
        f"""SELECT c.id, c.nome,
                   COALESCE(o.valor, 0) AS orc_centavos,
                   ABS(COALESCE(SUM(l.valor), 0)) AS real_centavos
            FROM categorias c
            LEFT JOIN orcamentos o
                   ON o.id_categoria = c.id
                  AND o.usuario_id = ?
                  AND o.ano_mes = ?
                  AND o.id_subcategoria IS NULL
            LEFT JOIN lancamentos l
                   ON l.id_categoria = c.id
                  AND l.usuario_id = ?
                  AND strftime('%Y-%m', COALESCE(l.data_pagamento, l.data_competencia)) = ?
                  AND l.valor < 0{where_casa}
            WHERE c.tipo = 'Despesa'
              AND (c.usuario_id = ? OR c.usuario_id IS NULL)
              AND COALESCE(c.ativo, 1) = 1
            GROUP BY c.id, c.nome, o.valor""",
        (uid, mes, uid, mes, *params_extra, uid)
    ).fetchall()

    categorias = []
    for r in rows:
        orc = int(r["orc_centavos"] or 0)
        real = int(r["real_centavos"] or 0)
        if orc == 0:
            continue
            
        pct = round(real / orc * 100, 1)
        restante = max(0, orc - real)
        limite_diario = round(restante / dias_restantes / 100, 2)
        
        # 🚀 NOVIDADE: Cálculo do "Dia Zero" (quando o dinheiro vai acabar)
        ritmo_diario = real / max(1, dia_atual)
        esgota_em_dias = round(restante / ritmo_diario, 0) if ritmo_diario > 0 else 999
        
        categorias.append({
            "id": r["id"],
            "nome": r["nome"],
            "orc_centavos": orc,
            "real_centavos": real,
            "pct": pct,
            "dias_restantes": dias_restantes,
            "limite_diario": limite_diario,
            "esgota_em_dias": int(esgota_em_dias),
            "status": "danger" if pct >= 90 else ("warning" if pct >= 70 else "success"),
        })

    categorias.sort(key=lambda x: -x["pct"])

    return {
        "categorias": categorias,
        "dia_atual": dia_atual,
        "dias_no_mes": dias_no_mes,
        "dias_restantes": dias_restantes,
    }


def detectar_anomalias_recorrentes(conn, uid: int) -> list:
    """
    Cruza recorrentes_execucoes e detecta valores atípicos (desvio > 30%).
    Retorna lista de alertas com descrição, valores e percentual de variação.
    """
    try:
        recorrentes = conn.execute(
            "SELECT r.id, r.descricao FROM recorrentes r "
            "WHERE r.usuario_id = ? AND COALESCE(r.ativo, 1) = 1",
            (uid,)
        ).fetchall()

        alertas = []
        for rec in recorrentes:
            rid = rec["id"]
            exec_rows = conn.execute(
                """SELECT e.ano_mes, l.valor
                   FROM recorrentes_execucoes e
                   JOIN lancamentos l ON l.id = e.lancamento_id
                   WHERE e.recorrente_id = ? AND e.usuario_id = ?
                   ORDER BY e.ano_mes DESC LIMIT 6""",
                (rid, uid)
            ).fetchall()

            if len(exec_rows) < 3:
                continue

            valores = [abs(int(r["valor"] or 0)) for r in exec_rows]
            valor_atual = valores[0]
            media_hist = sum(valores[1:]) / len(valores[1:])
            if media_hist == 0:
                continue

            variacao = (valor_atual - media_hist) / media_hist * 100
            if abs(variacao) >= 30:
                alertas.append({
                    "descricao": rec["descricao"],
                    "valor_atual_r": round(valor_atual / 100, 2),
                    "valor_medio_r": round(media_hist / 100, 2),
                    "variacao_pct": round(variacao, 1),
                    "tipo": "alta" if variacao > 0 else "baixa",
                })

        return alertas
    except Exception as e:
        _log.warning('[services_v21_additions] Erro em return alertas: %s', e)
        log.warning(f"[v21] detectar_anomalias_recorrentes: {e}")
        return []


# =============================================================================
# FASE 2 — COTAÇÕES DE ATIVOS
# =============================================================================

def buscar_cotacao_ativo(ticker: str, token: str = "") -> dict:
    """
    Busca cotação de ativo via Brapi (foco B3) com fallback para Yahoo Finance.
    Retorna: {preco, variacao_pct, nome, fonte} ou {} em caso de falha.
    """
    ticker = ticker.upper().strip()
    if not ticker:
        return {}

    # 1. Tenta Brapi (gratuito, foco em B3)
    try:
        brapi_url = f"https://brapi.dev/api/quote/{ticker}"
        if token:
            brapi_url += f"?token={token}"
        req = urllib.request.Request(brapi_url, headers={"User-Agent": "FinancasPro/24"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = _json.loads(resp.read().decode())
        result = data.get("results", [{}])[0]
        if result.get("regularMarketPrice"):
            return {
                "preco": float(result["regularMarketPrice"]),
                "variacao_pct": float(result.get("regularMarketChangePercent", 0.0)),
                "nome": result.get("shortName", ticker),
                "fonte": "brapi",
            }
    except Exception as _e:
        _log.warning('[services_v21_additions] Erro em }: %s', _e)
        log.debug('[cotacoes] brapi fallback ticker=%s: %s', ticker, _e)

    # 2. Fallback: Yahoo Finance (Global - Não força mais o .SA, liberando Crypto e Ações Internacionais)
    try:
        # 🐛 FIX: Não forçamos mais o .SA na URL bruta. O Yahoo Finance agora buscará o Ticker nativo
        # Isso permite encontrar AAPL (Apple) ou BTC-USD (Bitcoin) perfeitamente.
        yf_url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range=1d&interval=1d"
        req = urllib.request.Request(yf_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = _json.loads(resp.read().decode())
        meta = data["chart"]["result"][0]["meta"]
        preco = float(meta.get("regularMarketPrice", 0))
        prev = float(meta.get("chartPreviousClose", preco) or preco)
        variacao = ((preco - prev) / prev * 100) if prev > 0 else 0.0
        return {
            "preco": preco,
            "variacao_pct": round(variacao, 2),
            "nome": meta.get("symbol", ticker),
            "fonte": "yahoo",
        }
    except Exception as _e:
        _log.warning('[services_v21_additions] Erro em }: %s', _e)
        log.warning('[services_v21_additions] Erro silenciado (linha ~263): %s', _e)  # auto-logged
        pass

    return {}


# =============================================================================
# FASE 2 — APRENDIZADO DE CATEGORIZAÇÃO
# =============================================================================

def _norm_desc_categoria(texto: str) -> str:
    base = _unicodedata.normalize('NFKD', str(texto or '').strip().lower())
    base = ''.join(ch for ch in base if not _unicodedata.combining(ch))
    base = _re.sub(r'[^a-z0-9 ]', ' ', base)
    return _re.sub(r'\s+', ' ', base).strip()


def buscar_feedback_categorizacao(conn, uid: int, descricao: str, meio_pagamento: str = '') -> dict:
    desc_norm = _norm_desc_categoria(descricao)
    if not desc_norm:
        return {}
    desc_hash = _hashlib.sha256(desc_norm.encode('utf-8', 'ignore')).hexdigest()
    try:
        row = conn.execute(
            """
            SELECT f.id_categoria_aplicada, f.id_subcategoria_aplicada,
                   c.nome AS nome_categoria,
                   s.nome AS nome_subcategoria,
                   f.fonte_sugestao,
                   f.confianca_sugestao,
                   f.aceita
              FROM ia_categorizacao_feedback f
              LEFT JOIN categorias c ON c.id = f.id_categoria_aplicada
              LEFT JOIN subcategorias s ON s.id = f.id_subcategoria_aplicada
             WHERE f.usuario_id = ?
               AND f.descricao_hash = ?
               AND (? = '' OR f.meio_pagamento = ? OR f.meio_pagamento = '')
             ORDER BY CASE WHEN ? <> '' AND f.meio_pagamento = ? THEN 0 ELSE 1 END, f.updated_at DESC, f.id DESC
             LIMIT 1
            """,
            (uid, desc_hash, str(meio_pagamento or ''), str(meio_pagamento or ''), str(meio_pagamento or ''), str(meio_pagamento or '')),
        ).fetchone()
    except Exception as e:
        _log.debug('[services_v21] buscar_feedback_categorizacao: %s', e)
        return {}

    if not row or not row['id_categoria_aplicada']:
        return {}
    return {
        'id_categoria': int(row['id_categoria_aplicada']),
        'id_subcategoria': int(row['id_subcategoria_aplicada']) if row['id_subcategoria_aplicada'] is not None else None,
        'nome_categoria': row['nome_categoria'] or '',
        'nome_subcategoria': row['nome_subcategoria'] or '',
        'confianca': float(row['confianca_sugestao'] or 0.99),
        'fonte_categoria': 'aprendizado',
        'auto_aprovavel': True,
        'aceita': bool(int(row['aceita'] or 0)),
    }


def registrar_feedback_categorizacao(
    conn,
    uid: int,
    descricao: str,
    id_categoria_aplicada: Optional[int],
    id_subcategoria_aplicada: Optional[int] = None,
    *,
    id_categoria_sugerida: Optional[int] = None,
    id_subcategoria_sugerida: Optional[int] = None,
    fonte_sugestao: str = '',
    confianca_sugestao: Optional[float] = None,
    meio_pagamento: str = '',
) -> bool:
    desc_norm = _norm_desc_categoria(descricao)
    if not desc_norm or not id_categoria_aplicada:
        return False
    desc_hash = _hashlib.sha256(desc_norm.encode('utf-8', 'ignore')).hexdigest()
    aceita = int(
        id_categoria_sugerida is not None
        and int(id_categoria_sugerida) == int(id_categoria_aplicada)
        and ((id_subcategoria_sugerida is None and id_subcategoria_aplicada in (None, ''))
             or (id_subcategoria_sugerida is not None and id_subcategoria_aplicada is not None and int(id_subcategoria_sugerida) == int(id_subcategoria_aplicada)))
    )
    try:
        conn.execute(
            """
            INSERT INTO ia_categorizacao_feedback (
                usuario_id, descricao_norm, descricao_hash, meio_pagamento,
                id_categoria_sugerida, id_subcategoria_sugerida,
                id_categoria_aplicada, id_subcategoria_aplicada,
                fonte_sugestao, confianca_sugestao, aceita, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'), datetime('now'))
            ON CONFLICT(usuario_id, descricao_hash, meio_pagamento)
            DO UPDATE SET
                id_categoria_sugerida = excluded.id_categoria_sugerida,
                id_subcategoria_sugerida = excluded.id_subcategoria_sugerida,
                id_categoria_aplicada = excluded.id_categoria_aplicada,
                id_subcategoria_aplicada = excluded.id_subcategoria_aplicada,
                fonte_sugestao = excluded.fonte_sugestao,
                confianca_sugestao = excluded.confianca_sugestao,
                aceita = excluded.aceita,
                descricao_norm = excluded.descricao_norm,
                updated_at = datetime('now')
            """,
            (
                uid,
                desc_norm,
                desc_hash,
                str(meio_pagamento or ''),
                int(id_categoria_sugerida) if id_categoria_sugerida else None,
                int(id_subcategoria_sugerida) if id_subcategoria_sugerida else None,
                int(id_categoria_aplicada),
                int(id_subcategoria_aplicada) if id_subcategoria_aplicada else None,
                str(fonte_sugestao or '')[:40],
                float(confianca_sugestao) if confianca_sugestao is not None else None,
                aceita,
            ),
        )
        return True
    except Exception as e:
        _log.warning('[services_v21] registrar_feedback_categorizacao: %s', e)
        return False


# =============================================================================
# FASE 2 — SUGESTÃO DE CATEGORIA COM ALTA CONFIANÇA
# =============================================================================

def sugerir_categoria_alta_confianca(conn, uid: int, descricao: str,
                                      valor_centavos: int,
                                      limiar: float = 0.95,
                                      meio_pagamento: str = '') -> dict:
    """
    Versão melhorada de sugestão de categoria.
    Combina: regras exatas (conf=1.0) + Jaccard ponderado por frequência.
    Retorna flag 'auto_aprovavel' se confiança >= limiar.
    """
    if not descricao:
        return {}

    feedback = buscar_feedback_categorizacao(conn, uid, descricao, meio_pagamento=meio_pagamento)
    if feedback:
        return feedback

    # 1. Testa regras exatas (confiança máxima = 1.0)
    try:
        from services import _apply_regras
        regra_id, cat_id_r, sub_id_r = _apply_regras(conn, uid, descricao, "")
        if regra_id and cat_id_r:
            cat_row = conn.execute(
                "SELECT c.nome AS cat_nome, s.nome AS sub_nome FROM categorias c LEFT JOIN subcategorias s ON s.id = ? WHERE c.id = ?",
                (sub_id_r, cat_id_r),
            ).fetchone()
            return {
                "id_categoria": cat_id_r,
                "id_subcategoria": sub_id_r,
                "nome_categoria": cat_row["cat_nome"] if cat_row else "",
                "nome_subcategoria": cat_row["sub_nome"] if cat_row else "",
                "confianca": 1.0,
                "fonte_categoria": "regra",
                "auto_aprovavel": True,
            }
    except Exception as _e:
        _log.warning('[services_v21_additions] Erro em }: %s', _e)
        log.debug('[services_v21] sugerir_categoria_alta_confianca: %s', _e)

    # 2. Jaccard ponderado por frequência
    desc_norm = _re.sub(r'[^a-z0-9 ]', '', descricao.lower().strip())
    palavras = [p for p in desc_norm.split() if len(p) >= 3]
    if not palavras:
        return {}

    try:
        resultados = conn.execute(
            """SELECT l.id_categoria, l.id_subcategoria,
                      c.nome AS cat_nome,
                      s.nome AS sub_nome,
                      COUNT(*) AS freq,
                      lower(l.descricao) AS desc_lower
               FROM lancamentos l
               JOIN categorias c ON c.id = l.id_categoria
               LEFT JOIN subcategorias s ON s.id = l.id_subcategoria
               WHERE l.usuario_id = ?
                 AND l.id_categoria IS NOT NULL
                 AND date(l.data_competencia) >= date('now','-365 day')
               GROUP BY l.id_categoria, l.id_subcategoria, lower(l.descricao), c.nome, s.nome
               ORDER BY freq DESC
               LIMIT 300""",
            (uid,)
        ).fetchall()

        melhor = None
        melhor_score = 0.0

        for row in resultados:
            desc_hist = _re.sub(r'[^a-z0-9 ]', '',
                                (row['desc_lower'] or '').lower())
            palavras_hist = set(p for p in desc_hist.split() if len(p) >= 3)
            palavras_busca = set(palavras)
            if not palavras_hist:
                continue
            intersec = palavras_busca & palavras_hist
            if not intersec:
                continue
            jaccard = len(intersec) / len(palavras_busca | palavras_hist)
            score = jaccard * min(1.0, row['freq'] / 3.0)
            if score > melhor_score:
                melhor_score = score
                melhor = row

        if melhor and melhor_score >= 0.15:
            return {
                "id_categoria": melhor["id_categoria"],
                "id_subcategoria": melhor["id_subcategoria"],
                "nome_categoria": melhor["cat_nome"],
                "nome_subcategoria": melhor["sub_nome"] or '',
                "confianca": round(melhor_score, 3),
                "fonte_categoria": "historico",
                "auto_aprovavel": melhor_score >= limiar,
            }
    except Exception as e:
        _log.warning('[services_v21_additions] Erro em }: %s', e)
        log.warning(f"[v21] sugerir_categoria_alta_confianca: {e}")

    return {}