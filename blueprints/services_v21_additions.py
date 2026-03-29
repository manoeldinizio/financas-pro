# services_v21_additions.py  (v23/v24 Inovado)
# Este arquivo contém TODAS as novas funções do patch, incluindo Inovações Preditivas.
# Ele é importado pelo services.py e pelos blueprints.

from __future__ import annotations

import statistics
import re as _re
import hashlib as _hashlib
import logging
from collections import defaultdict
import sqlite3
import requests
_log = logging.getLogger(__name__)
import calendar as _cal
import urllib.request
import json as _json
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
# FASE 2B — SUGESTÃO OPERACIONAL MULTICANAL
# =============================================================================

import unicodedata as _ud


def _normalizar_texto_operacional(texto: str) -> str:
    base = _ud.normalize('NFKD', str(texto or '').strip().lower())
    base = ''.join(ch for ch in base if not _ud.combining(ch))
    base = _re.sub(r'[^a-z0-9 ]+', ' ', base)
    return ' '.join(base.split())


def _tokens_operacionais(texto: str) -> set[str]:
    return {t for t in _normalizar_texto_operacional(texto).split() if len(t) >= 3}


def _nome_conta_por_id(conn, conta_id: Any) -> Optional[str]:
    try:
        cid = int(conta_id or 0)
    except (ValueError, TypeError):
        return None
    if cid <= 0:
        return None
    row = conn.execute('SELECT nome FROM contas WHERE id=?', (cid,)).fetchone()
    return row['nome'] if row else None


def _resultado_operacional(conn, *, meio_pagamento: str = '', periodicidade: str = '', debito_automatico: bool = False,
                           possivel_transferencia: bool = False, conta_origem_id: Any = None, conta_destino_id: Any = None,
                           confianca: float = 0.0, fonte: str = '', auto_aprovavel: bool = False,
                           convergencia: float = 0.0, evidencias: int = 0) -> dict:
    meio_final = str(meio_pagamento or '').strip()
    origem_id = int(conta_origem_id or 0) if str(conta_origem_id or '').strip() else 0
    destino_id = int(conta_destino_id or 0) if str(conta_destino_id or '').strip() else 0
    return {
        'meio_pagamento_sugerido': meio_final or None,
        'meio_nome_sugerido': _rotulo_meio_pagamento(conn, meio_final) if meio_final else None,
        'periodicidade_recorrencia': str(periodicidade or '').strip(),
        'debito_automatico': bool(debito_automatico),
        'possivel_transferencia': bool(possivel_transferencia),
        'conta_origem_id': origem_id or None,
        'conta_origem_nome': _nome_conta_por_id(conn, origem_id),
        'conta_destino_id': destino_id or None,
        'conta_destino_nome': _nome_conta_por_id(conn, destino_id),
        'fonte_operacional': str(fonte or ''),
        'confianca_operacional': round(float(confianca or 0.0), 3),
        'convergencia_operacional': round(float(convergencia or 0.0), 3),
        'evidencias_operacionais': int(evidencias or 0),
        'auto_aprovavel_operacional': bool(auto_aprovavel),
    }


def _rotulo_meio_pagamento(conn, meio: str) -> str:
    meio = str(meio or '').strip()
    if not meio:
        return 'Dinheiro'
    try:
        if meio.startswith('conta_'):
            cid = int(meio.split('_', 1)[1])
            row = conn.execute('SELECT nome FROM contas WHERE id=?', (cid,)).fetchone()
            return f"Conta: {row['nome']}" if row else 'Conta'
        if meio.startswith('cartao_'):
            cid = int(meio.split('_', 1)[1])
            row = conn.execute('SELECT nome FROM cartoes WHERE id=?', (cid,)).fetchone()
            return f"Cartão: {row['nome']}" if row else 'Cartão'
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError):
        pass
    mapa = {'pix': 'Pix', 'dinheiro': 'Dinheiro', 'boleto': 'Boleto'}
    return mapa.get(meio, meio.replace('_', ' ').title())


def _detectar_transferencia_contexto(conn, uid: int, descricao: str) -> dict:
    texto = _normalizar_texto_operacional(descricao)
    if not texto:
        return {}

    keywords = [
        'transferencia interna', 'transferencia entre contas', 'transf entre contas',
        'resgate poupanca', 'resgate investimento', 'aplicacao cdb', 'aplicacao tesouro'
    ]
    encontrou_kw = any(k in texto for k in keywords)
    contas = [dict(r) for r in conn.execute('SELECT id, nome FROM contas WHERE usuario_id=? ORDER BY nome', (uid,)).fetchall()]
    hits = []
    for conta in contas:
        nome_norm = _normalizar_texto_operacional(conta.get('nome') or '')
        if not nome_norm:
            continue
        partes = [p for p in nome_norm.split() if len(p) >= 3]
        if nome_norm in texto or (partes and all(p in texto for p in partes[:2])):
            hits.append(conta)
    if len(hits) >= 2 or (encontrou_kw and hits):
        origem = hits[0] if hits else None
        destino = hits[1] if len(hits) > 1 else None
        return {
            'possivel_transferencia': True,
            'conta_origem_id': origem.get('id') if origem else None,
            'conta_origem_nome': origem.get('nome') if origem else None,
            'conta_destino_id': destino.get('id') if destino else None,
            'conta_destino_nome': destino.get('nome') if destino else None,
            'confianca_transferencia': 0.96 if len(hits) >= 2 else 0.81,
        }
    if any(k in texto for k in ['transferencia', 'transferencia recebida', 'transf']) and 'pix' not in texto:
        return {'possivel_transferencia': True, 'confianca_transferencia': 0.72}
    return {}


def registrar_feedback_operacional(
    conn,
    uid: int,
    descricao: str,
    *,
    meio_aplicado: str = '',
    periodicidade_aplicada: str = '',
    debito_automatico_aplicado: bool = False,
    transferencia_aplicada: bool = False,
    conta_origem_aplicada: Any = None,
    conta_destino_aplicada: Any = None,
    sugestao: Optional[dict] = None,
    fonte_sugestao: str = '',
    confianca_sugestao: Any = None,
    canal: str = '',
) -> bool:
    texto_norm = _normalizar_texto_feedback(descricao)
    if not texto_norm:
        return False

    sugestao = sugestao or {}
    meio_aplicado = str(meio_aplicado or '').strip().lower()[:60]
    periodicidade_aplicada = str(periodicidade_aplicada or '').strip().lower()[:20]
    debito_aplicado = 1 if debito_automatico_aplicado else 0
    transferencia_aplicada_int = 1 if transferencia_aplicada else 0
    origem_aplicada = int(conta_origem_aplicada or 0) if str(conta_origem_aplicada or '').strip() else 0
    destino_aplicada = int(conta_destino_aplicada or 0) if str(conta_destino_aplicada or '').strip() else 0

    meio_sugerido = str(sugestao.get('meio_pagamento_sugerido') or sugestao.get('sugestao_meio_pagamento') or '').strip().lower()[:60]
    periodicidade_sugerida = str(sugestao.get('periodicidade_recorrencia') or '').strip().lower()[:20]
    debito_sugerido = 1 if sugestao.get('debito_automatico') else 0
    transferencia_sugerida = 1 if (sugestao.get('possivel_transferencia') or sugestao.get('eh_transferencia')) else 0
    origem_sugerida = int(sugestao.get('conta_origem_id') or 0) if str(sugestao.get('conta_origem_id') or '').strip() else 0
    destino_sugerida = int(sugestao.get('conta_destino_id') or 0) if str(sugestao.get('conta_destino_id') or '').strip() else 0

    aceita = int(
        meio_sugerido == meio_aplicado
        and periodicidade_sugerida == periodicidade_aplicada
        and debito_sugerido == debito_aplicado
        and transferencia_sugerida == transferencia_aplicada_int
        and origem_sugerida == origem_aplicada
        and destino_sugerida == destino_aplicada
    )
    try:
        confianca = float(confianca_sugestao if confianca_sugestao is not None else (sugestao.get('confianca_operacional') or 0.0))
    except (requests.exceptions.RequestException, ConnectionError, TimeoutError):
        confianca = None

    descricao_hash = _hash_texto_feedback(texto_norm)
    conn.execute(
        """INSERT INTO ia_operacional_feedback (
               usuario_id, descricao_norm, descricao_hash,
               meio_sugerido, periodicidade_sugerida, debito_sugerido, transferencia_sugerida,
               conta_origem_sugerida, conta_destino_sugerida,
               meio_aplicado, periodicidade_aplicada, debito_aplicado, transferencia_aplicada,
               conta_origem_aplicada, conta_destino_aplicada,
               fonte_sugestao, confianca_sugestao, aceita, canal,
               total_confirmacoes, total_correcoes, updated_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, datetime('now'))
           ON CONFLICT(usuario_id, descricao_hash, meio_aplicado, periodicidade_aplicada, debito_aplicado, transferencia_aplicada, conta_origem_aplicada, conta_destino_aplicada) DO UPDATE SET
               descricao_norm = excluded.descricao_norm,
               meio_sugerido = excluded.meio_sugerido,
               periodicidade_sugerida = excluded.periodicidade_sugerida,
               debito_sugerido = excluded.debito_sugerido,
               transferencia_sugerida = excluded.transferencia_sugerida,
               conta_origem_sugerida = excluded.conta_origem_sugerida,
               conta_destino_sugerida = excluded.conta_destino_sugerida,
               fonte_sugestao = CASE WHEN excluded.fonte_sugestao <> '' THEN excluded.fonte_sugestao ELSE fonte_sugestao END,
               confianca_sugestao = COALESCE(excluded.confianca_sugestao, confianca_sugestao),
               aceita = excluded.aceita,
               canal = CASE WHEN excluded.canal <> '' THEN excluded.canal ELSE canal END,
               total_confirmacoes = COALESCE(total_confirmacoes, 0) + 1,
               total_correcoes = COALESCE(total_correcoes, 0) + CASE WHEN excluded.aceita = 1 THEN 0 ELSE 1 END,
               updated_at = datetime('now')""",
        (
            int(uid), texto_norm, descricao_hash,
            meio_sugerido, periodicidade_sugerida, debito_sugerido, transferencia_sugerida,
            origem_sugerida, destino_sugerida,
            meio_aplicado, periodicidade_aplicada, debito_aplicado, transferencia_aplicada_int,
            origem_aplicada, destino_aplicada,
            str(fonte_sugestao or sugestao.get('fonte_operacional') or '')[:40],
            confianca,
            aceita,
            str(canal or '')[:30],
            0 if aceita else 1,
        ),
    )
    return True


def _buscar_feedback_operacional(conn, uid: int, descricao: str, meio_atual: str = '') -> dict:
    texto_norm = _normalizar_texto_feedback(descricao)
    if not texto_norm:
        return {}

    descricao_hash = _hash_texto_feedback(texto_norm)
    meio_atual = str(meio_atual or '').strip().lower()[:60]
    rows = conn.execute(
        """SELECT * FROM ia_operacional_feedback
               WHERE usuario_id=? AND descricao_hash=?
               ORDER BY COALESCE(total_confirmacoes, 0) DESC, updated_at DESC
               LIMIT 12""",
        (uid, descricao_hash),
    ).fetchall()

    melhor_row = None
    melhor_score = 0.0
    for row in rows:
        confirmacoes, correcoes, total, taxa = _feedback_metricas(row)
        bonus_meio = 0.02 if meio_atual and str(row['meio_aplicado'] or '') == meio_atual else 0.0
        score = min(0.995, 0.94 + bonus_meio + min(0.025, confirmacoes * 0.004) - min(0.08, correcoes * 0.025))
        if taxa >= 0.72 and score > melhor_score:
            melhor_row = (row, score, total, taxa, correcoes)
            melhor_score = score

    if melhor_row:
        row, score, total, taxa, correcoes = melhor_row
        return _resultado_operacional(
            conn,
            meio_pagamento=row['meio_aplicado'],
            periodicidade=row['periodicidade_aplicada'],
            debito_automatico=bool(row['debito_aplicado']),
            possivel_transferencia=bool(row['transferencia_aplicada']),
            conta_origem_id=row['conta_origem_aplicada'],
            conta_destino_id=row['conta_destino_aplicada'],
            confianca=score,
            fonte='feedback_operacional_exato',
            auto_aprovavel=bool(total >= 2 and taxa >= 0.84 and correcoes <= 1 and not bool(row['transferencia_aplicada'])),
            convergencia=taxa,
            evidencias=total,
        )

    rows = conn.execute(
        """SELECT * FROM ia_operacional_feedback
               WHERE usuario_id=?
               ORDER BY COALESCE(total_confirmacoes, 0) DESC, updated_at DESC
               LIMIT 240""",
        (uid,),
    ).fetchall()
    tokens_busca = set(texto_norm.split())
    grupos: dict[tuple[Any, ...], dict[str, Any]] = {}
    suporte_total = 0.0
    for row in rows:
        hist_norm = str(row['descricao_norm'] or '').strip()
        if not hist_norm:
            continue
        tokens_hist = set(hist_norm.split())
        inter = tokens_busca & tokens_hist
        if not inter:
            continue
        jacc = len(inter) / max(1, len(tokens_busca | tokens_hist))
        confirmacoes, correcoes, total, taxa = _feedback_metricas(row)
        peso = min(1.6, 0.70 + (confirmacoes * 0.08))
        penalidade = min(0.30, correcoes * 0.05)
        bonus_meio = 0.05 if meio_atual and str(row['meio_aplicado'] or '') == meio_atual else 0.0
        suporte = max(0.0, (jacc * peso * max(0.55, taxa)) - penalidade + bonus_meio)
        if suporte < 0.12:
            continue
        chave = (
            str(row['meio_aplicado'] or ''),
            str(row['periodicidade_aplicada'] or ''),
            int(row['debito_aplicado'] or 0),
            int(row['transferencia_aplicada'] or 0),
            int(row['conta_origem_aplicada'] or 0),
            int(row['conta_destino_aplicada'] or 0),
        )
        bucket = grupos.setdefault(chave, {'suporte': 0.0, 'evidencias': 0, 'confirmacoes': 0, 'correcoes': 0, 'melhor_suporte': 0.0})
        bucket['suporte'] += suporte
        bucket['evidencias'] += total
        bucket['confirmacoes'] += confirmacoes
        bucket['correcoes'] += correcoes
        bucket['melhor_suporte'] = max(bucket['melhor_suporte'], suporte)
        suporte_total += suporte

    if grupos and suporte_total > 0:
        chave, melhor = max(grupos.items(), key=lambda kv: kv[1]['suporte'])
        convergencia = melhor['suporte'] / suporte_total
        taxa = melhor['confirmacoes'] / max(1, melhor['confirmacoes'] + melhor['correcoes'])
        confianca = min(0.968, 0.46 + convergencia * 0.24 + min(0.14, melhor['confirmacoes'] * 0.018) + max(0.0, taxa - 0.70) * 0.14)
        if melhor['melhor_suporte'] >= 0.16 and confianca >= 0.72:
            meio_aplicado, periodicidade_aplicada, debito_aplicado, transferencia_aplicada, origem_aplicada, destino_aplicada = chave
            return _resultado_operacional(
                conn,
                meio_pagamento=meio_aplicado,
                periodicidade=periodicidade_aplicada,
                debito_automatico=bool(debito_aplicado),
                possivel_transferencia=bool(transferencia_aplicada),
                conta_origem_id=origem_aplicada,
                conta_destino_id=destino_aplicada,
                confianca=confianca,
                fonte='feedback_operacional_similar',
                auto_aprovavel=bool(confianca >= 0.93 and convergencia >= 0.74 and melhor['evidencias'] >= 2 and melhor['correcoes'] <= 1 and not bool(transferencia_aplicada)),
                convergencia=convergencia,
                evidencias=melhor['evidencias'],
            )

    return {}


def sugerir_contexto_operacional(conn, uid: int, descricao: str, valor_centavos: int = 0, *, meio_atual: str = '', limiar: float = 0.86) -> dict:
    """Sugere meio de pagamento, recorrência, débito automático e possível transferência.

    Nesta etapa, a autoaprovação só acontece quando existe convergência real
    entre as evidências operacionais, reduzindo decisões divergentes.
    """
    descricao = str(descricao or '').strip()
    if not descricao:
        return {}

    texto_norm = _normalizar_texto_operacional(descricao)
    tokens = _tokens_operacionais(descricao)
    base_transferencia = _detectar_transferencia_contexto(conn, uid, descricao)
    if not tokens:
        sugestao_feedback = _buscar_feedback_operacional(conn, uid, descricao, meio_atual=meio_atual)
        if sugestao_feedback:
            return sugestao_feedback
        return {**base_transferencia, 'convergencia_operacional': 0.0, 'evidencias_operacionais': 0, 'auto_aprovavel_operacional': False}

    try:
        sugestao_feedback = _buscar_feedback_operacional(conn, uid, descricao, meio_atual=meio_atual)
        if sugestao_feedback:
            sugestao_feedback['auto_aprovavel_operacional'] = bool(
                sugestao_feedback.get('confianca_operacional', 0) >= limiar
                and sugestao_feedback.get('convergencia_operacional', 0) >= 0.74
                and sugestao_feedback.get('evidencias_operacionais', 0) >= 2
                and not sugestao_feedback.get('possivel_transferencia')
            ) or bool(sugestao_feedback.get('auto_aprovavel_operacional'))
            return sugestao_feedback
    except Exception as e:
        _log.debug('[services_v21_additions] feedback operacional: %s', e)

    candidatos = []

    hist = conn.execute(
        """SELECT descricao, COALESCE(cliente_fornecedor,'') AS fornecedor, COALESCE(meio_pagamento,'') AS meio_pagamento,
                      COALESCE(periodicidade,'') AS periodicidade, COALESCE(tags,'') AS tags, COALESCE(recorrente,0) AS recorrente,
                      COUNT(*) AS freq
               FROM lancamentos
               WHERE usuario_id=?
                 AND date(data_competencia) >= date('now','-365 day')
                 AND descricao IS NOT NULL
               GROUP BY lower(descricao), lower(COALESCE(cliente_fornecedor,'')), COALESCE(meio_pagamento,''),
                        COALESCE(periodicidade,''), COALESCE(tags,''), COALESCE(recorrente,0)
               ORDER BY freq DESC
               LIMIT 320""",
        (uid,),
    ).fetchall()

    for row in hist:
        hist_tokens = _tokens_operacionais(f"{row['descricao']} {row['fornecedor']}")
        if not hist_tokens:
            continue
        inter = tokens & hist_tokens
        if not inter:
            continue
        jacc = len(inter) / max(1, len(tokens | hist_tokens))
        freq = max(1, int(row['freq'] or 0))
        suporte = jacc * min(1.8, 0.78 + (freq * 0.12))
        if suporte < 0.14:
            continue
        tags_norm = _normalizar_texto_operacional(row['tags'] or '')
        candidatos.append({
            'suporte': suporte,
            'evidencias': freq,
            'fonte': 'historico',
            'meio_pagamento_sugerido': str(row['meio_pagamento'] or '') or None,
            'periodicidade_recorrencia': str(row['periodicidade'] or '') if str(row['periodicidade'] or '') in {'mensal', 'semanal', 'anual'} else '',
            'debito_automatico': ('debito automatico' in tags_norm) or (int(row['recorrente'] or 0) == 1 and 'debito' in tags_norm),
            'possivel_transferencia': False,
            'conta_origem_id': None,
            'conta_origem_nome': None,
            'conta_destino_id': None,
            'conta_destino_nome': None,
        })

    try:
        recs = conn.execute(
            """SELECT descricao, meio_pagamento, frequencia, COALESCE(debito_automatico,0) AS debito_automatico
                   FROM recorrentes WHERE usuario_id=? AND COALESCE(ativo,1)=1""",
            (uid,),
        ).fetchall()
        for row in recs:
            hist_tokens = _tokens_operacionais(row['descricao'])
            if not hist_tokens:
                continue
            inter = tokens & hist_tokens
            if not inter:
                continue
            score = len(inter) / max(1, len(tokens | hist_tokens))
            suporte = score * 1.18
            if suporte < 0.16:
                continue
            candidatos.append({
                'suporte': suporte,
                'evidencias': 2,
                'fonte': 'recorrente',
                'meio_pagamento_sugerido': str(row['meio_pagamento'] or '') or None,
                'periodicidade_recorrencia': str(row['frequencia'] or '') if str(row['frequencia'] or '') in {'mensal', 'semanal', 'anual'} else '',
                'debito_automatico': bool(row['debito_automatico']),
                'possivel_transferencia': False,
                'conta_origem_id': None,
                'conta_origem_nome': None,
                'conta_destino_id': None,
                'conta_destino_nome': None,
            })
    except Exception as e:
        _log.debug('[services_v21_additions] recorrentes operacionais: %s', e)

    debito_por_texto = any(expr in texto_norm for expr in ['debito automatico', 'autodebito', 'auto debito', 'conta de luz', 'conta de agua'])
    recorrencia_texto = ''
    if any(expr in texto_norm for expr in ['mensalidade', 'assinatura', 'mensal', 'todo mes', 'fatura']):
        recorrencia_texto = 'mensal'
    elif any(expr in texto_norm for expr in ['semanal', 'toda semana']):
        recorrencia_texto = 'semanal'
    elif any(expr in texto_norm for expr in ['anual', 'todo ano']):
        recorrencia_texto = 'anual'

    if recorrencia_texto or debito_por_texto:
        candidatos.append({
            'suporte': 0.56 if (recorrencia_texto and debito_por_texto) else 0.46,
            'evidencias': 1,
            'fonte': 'heuristica',
            'meio_pagamento_sugerido': meio_atual or None,
            'periodicidade_recorrencia': recorrencia_texto or '',
            'debito_automatico': bool(debito_por_texto),
            'possivel_transferencia': False,
            'conta_origem_id': None,
            'conta_origem_nome': None,
            'conta_destino_id': None,
            'conta_destino_nome': None,
        })

    if base_transferencia.get('possivel_transferencia'):
        candidatos.append({
            'suporte': float(base_transferencia.get('confianca_transferencia') or 0.72),
            'evidencias': 2 if base_transferencia.get('conta_destino_id') else 1,
            'fonte': 'transferencia',
            'meio_pagamento_sugerido': None,
            'periodicidade_recorrencia': '',
            'debito_automatico': False,
            'possivel_transferencia': True,
            'conta_origem_id': base_transferencia.get('conta_origem_id'),
            'conta_origem_nome': base_transferencia.get('conta_origem_nome'),
            'conta_destino_id': base_transferencia.get('conta_destino_id'),
            'conta_destino_nome': base_transferencia.get('conta_destino_nome'),
        })

    if not candidatos:
        out = {**base_transferencia}
        if meio_atual:
            out['meio_pagamento_sugerido'] = meio_atual
            out['meio_nome_sugerido'] = _rotulo_meio_pagamento(conn, meio_atual)
        out.update({'periodicidade_recorrencia': '', 'debito_automatico': False, 'fonte_operacional': '', 'confianca_operacional': 0.0, 'convergencia_operacional': 0.0, 'evidencias_operacionais': 0, 'auto_aprovavel_operacional': False})
        return out

    grupos = {}
    suporte_total = 0.0
    for cand in candidatos:
        chave = (
            cand.get('meio_pagamento_sugerido') or '',
            cand.get('periodicidade_recorrencia') or '',
            1 if cand.get('debito_automatico') else 0,
            1 if cand.get('possivel_transferencia') else 0,
            cand.get('conta_origem_id') or 0,
            cand.get('conta_destino_id') or 0,
        )
        bucket = grupos.setdefault(chave, {
            'suporte': 0.0, 'evidencias': 0, 'fonte': cand.get('fonte') or '', 'sample': cand, 'fontes': defaultdict(float)
        })
        bucket['suporte'] += float(cand.get('suporte') or 0.0)
        bucket['evidencias'] += int(cand.get('evidencias') or 1)
        bucket['sample'] = cand if float(cand.get('suporte') or 0.0) >= float(bucket['sample'].get('suporte') or 0.0) else bucket['sample']
        bucket['fontes'][cand.get('fonte') or ''] += float(cand.get('suporte') or 0.0)
        fonte_vencedora = max(bucket['fontes'].items(), key=lambda kv: kv[1])[0]
        bucket['fonte'] = fonte_vencedora
        suporte_total += float(cand.get('suporte') or 0.0)

    _, melhor = max(grupos.items(), key=lambda kv: kv[1]['suporte'])
    sample = melhor['sample']
    convergencia = melhor['suporte'] / max(0.001, suporte_total)
    confianca = min(0.99, 0.46 + min(0.22, melhor['suporte'] * 0.14) + max(0.0, convergencia - 0.42) * 0.42 + min(0.16, max(0, melhor['evidencias'] - 1) * 0.026))
    if sample.get('possivel_transferencia'):
        confianca = max(confianca, float(base_transferencia.get('confianca_transferencia') or 0.72))

    meio_sugerido = sample.get('meio_pagamento_sugerido') or (meio_atual if not sample.get('possivel_transferencia') else None)
    out = {
        **base_transferencia,
        'meio_pagamento_sugerido': meio_sugerido,
        'meio_nome_sugerido': _rotulo_meio_pagamento(conn, meio_sugerido) if meio_sugerido else None,
        'periodicidade_recorrencia': sample.get('periodicidade_recorrencia') or '',
        'debito_automatico': bool(sample.get('debito_automatico')),
        'fonte_operacional': sample.get('fonte') or '',
        'confianca_operacional': round(confianca, 3),
        'convergencia_operacional': round(convergencia, 3),
        'evidencias_operacionais': int(melhor['evidencias'] or 0),
        'possivel_transferencia': bool(sample.get('possivel_transferencia') or base_transferencia.get('possivel_transferencia')),
        'conta_origem_id': sample.get('conta_origem_id') or base_transferencia.get('conta_origem_id'),
        'conta_origem_nome': sample.get('conta_origem_nome') or base_transferencia.get('conta_origem_nome'),
        'conta_destino_id': sample.get('conta_destino_id') or base_transferencia.get('conta_destino_id'),
        'conta_destino_nome': sample.get('conta_destino_nome') or base_transferencia.get('conta_destino_nome'),
    }
    if out.get('possivel_transferencia') and out.get('periodicidade_recorrencia') == '':
        out['debito_automatico'] = False

    out['auto_aprovavel_operacional'] = bool(
        out.get('confianca_operacional', 0) >= limiar
        and out.get('convergencia_operacional', 0) >= 0.72
        and out.get('evidencias_operacionais', 0) >= 2
        and not out.get('possivel_transferencia')
    )
    return out


# =============================================================================
# FASE 2 — SUGESTÃO DE CATEGORIA COM ALTA CONFIANÇA
# =============================================================================

def _normalizar_texto_feedback(texto: str) -> str:
    base = _normalizar_texto_operacional(texto or '')
    if not base:
        return ''
    tokens = [t for t in base.split() if len(t) >= 2]
    return ' '.join(tokens[:16]).strip()


def _hash_texto_feedback(texto_norm: str) -> str:
    return _hashlib.sha256((texto_norm or '').encode('utf-8')).hexdigest()[:32]


def _montar_trilha_categoria(conn, id_categoria: Any, id_subcategoria: Any) -> dict:
    if not id_categoria:
        return {}
    row = conn.execute(
        """SELECT c.nome AS nome_categoria, s.nome AS nome_subcategoria
               FROM categorias c
               LEFT JOIN subcategorias s ON s.id = ?
               WHERE c.id = ?""",
        (id_subcategoria, id_categoria),
    ).fetchone()
    if not row:
        return {}
    nome_categoria = row['nome_categoria']
    nome_subcategoria = row['nome_subcategoria']
    return {
        'nome_categoria': nome_categoria,
        'nome_subcategoria': nome_subcategoria,
        'trilha_categoria': f"{nome_categoria} › {nome_subcategoria}" if nome_subcategoria else nome_categoria,
    }


def _feedback_metricas(row: Any) -> tuple[int, int, int, float]:
    confirmacoes = max(0, int((row['total_confirmacoes'] if row else 0) or 0))
    correcoes = max(0, int((row['total_correcoes'] if row else 0) or 0))
    total = max(1, confirmacoes + correcoes)
    taxa_confirmacao = confirmacoes / total
    return confirmacoes, correcoes, total, taxa_confirmacao


def _resultado_categoria(conn, id_categoria: Any, id_subcategoria: Any, *, confianca: float, fonte: str,
                         auto_aprovavel: bool = False, convergencia: float = 0.0, evidencias: int = 0) -> dict:
    detalhes = _montar_trilha_categoria(conn, id_categoria, id_subcategoria)
    return {
        'id_categoria': id_categoria,
        'id_subcategoria': id_subcategoria,
        'confianca': round(float(confianca or 0.0), 3),
        'fonte_categoria': fonte,
        'auto_aprovavel': bool(auto_aprovavel),
        'convergencia_categoria': round(float(convergencia or 0.0), 3),
        'evidencias_categoria': int(evidencias or 0),
        **detalhes,
    }


def registrar_feedback_categorizacao(
    conn,
    uid: int,
    descricao: str,
    meio_pagamento: str,
    id_categoria_aplicada: Any,
    id_subcategoria_aplicada: Any = None,
    *,
    id_categoria_sugerida: Any = None,
    id_subcategoria_sugerida: Any = None,
    fonte_sugestao: str = '',
    confianca_sugestao: Any = None,
    canal: str = '',
) -> bool:
    texto_norm = _normalizar_texto_feedback(descricao)
    if not texto_norm or not id_categoria_aplicada:
        return False

    meio_pagamento = str(meio_pagamento or '').strip().lower()[:60]
    aceita = int(
        bool(id_categoria_sugerida)
        and int(id_categoria_sugerida or 0) == int(id_categoria_aplicada or 0)
        and int(id_subcategoria_sugerida or 0) == int(id_subcategoria_aplicada or 0)
    )
    descricao_hash = _hash_texto_feedback(texto_norm)
    try:
        confianca = float(confianca_sugestao) if confianca_sugestao is not None else None
    except (ValueError, TypeError):
        confianca = None

    conn.execute(
        """INSERT INTO ia_categorizacao_feedback (
               usuario_id, descricao_norm, descricao_hash, meio_pagamento,
               id_categoria_sugerida, id_subcategoria_sugerida,
               id_categoria_aplicada, id_subcategoria_aplicada,
               fonte_sugestao, confianca_sugestao, aceita, canal,
               total_confirmacoes, total_correcoes, updated_at
           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, datetime('now'))
           ON CONFLICT(usuario_id, descricao_hash, meio_pagamento) DO UPDATE SET
               descricao_norm = excluded.descricao_norm,
               id_categoria_sugerida = excluded.id_categoria_sugerida,
               id_subcategoria_sugerida = excluded.id_subcategoria_sugerida,
               id_categoria_aplicada = excluded.id_categoria_aplicada,
               id_subcategoria_aplicada = excluded.id_subcategoria_aplicada,
               fonte_sugestao = CASE WHEN excluded.fonte_sugestao <> '' THEN excluded.fonte_sugestao ELSE fonte_sugestao END,
               confianca_sugestao = COALESCE(excluded.confianca_sugestao, confianca_sugestao),
               aceita = excluded.aceita,
               canal = CASE WHEN excluded.canal <> '' THEN excluded.canal ELSE canal END,
               total_confirmacoes = COALESCE(total_confirmacoes, 0) + 1,
               total_correcoes = COALESCE(total_correcoes, 0) + CASE WHEN excluded.aceita = 1 THEN 0 ELSE 1 END,
               updated_at = datetime('now')""",
        (
            int(uid), texto_norm, descricao_hash, meio_pagamento,
            int(id_categoria_sugerida) if id_categoria_sugerida else None,
            int(id_subcategoria_sugerida) if id_subcategoria_sugerida else None,
            int(id_categoria_aplicada),
            int(id_subcategoria_aplicada) if id_subcategoria_aplicada else None,
            str(fonte_sugestao or '')[:40],
            confianca,
            aceita,
            str(canal or '')[:30],
            0 if aceita else 1,
        ),
    )
    return True


def _buscar_feedback_categorizacao(conn, uid: int, descricao: str, meio_pagamento: str = '') -> dict:
    texto_norm = _normalizar_texto_feedback(descricao)
    if not texto_norm:
        return {}

    meio_pagamento = str(meio_pagamento or '').strip().lower()[:60]
    descricao_hash = _hash_texto_feedback(texto_norm)

    exatos = []
    if meio_pagamento:
        row = conn.execute(
            """SELECT * FROM ia_categorizacao_feedback
                   WHERE usuario_id=? AND descricao_hash=? AND meio_pagamento=?
                   ORDER BY updated_at DESC LIMIT 1""",
            (uid, descricao_hash, meio_pagamento),
        ).fetchone()
        if row:
            exatos.append((row, 0.972))

    row = conn.execute(
        """SELECT * FROM ia_categorizacao_feedback
               WHERE usuario_id=? AND descricao_hash=? AND (meio_pagamento='' OR meio_pagamento IS NULL)
               ORDER BY updated_at DESC LIMIT 1""",
        (uid, descricao_hash),
    ).fetchone()
    if row:
        exatos.append((row, 0.956 if not meio_pagamento else 0.948))

    melhor_exato = None
    melhor_score = 0.0
    for row, base in exatos:
        confirmacoes, correcoes, total, taxa = _feedback_metricas(row)
        score = min(0.999, base + min(0.02, confirmacoes * 0.004) - min(0.06, correcoes * 0.02))
        if taxa >= 0.75 and score > melhor_score:
            melhor_exato = (row, score, total, taxa, correcoes)
            melhor_score = score

    if melhor_exato:
        row, score, total, taxa, correcoes = melhor_exato
        return _resultado_categoria(
            conn,
            row['id_categoria_aplicada'],
            row['id_subcategoria_aplicada'],
            confianca=score,
            fonte='feedback_exato',
            auto_aprovavel=bool(total >= 2 and taxa >= 0.84 and correcoes <= 1),
            convergencia=taxa,
            evidencias=total,
        )

    rows = conn.execute(
        """SELECT * FROM ia_categorizacao_feedback
               WHERE usuario_id=?
                 AND (meio_pagamento=? OR meio_pagamento='' OR meio_pagamento IS NULL)
               ORDER BY COALESCE(total_confirmacoes, 0) DESC, updated_at DESC
               LIMIT 220""",
        (uid, meio_pagamento),
    ).fetchall()
    tokens_busca = set(texto_norm.split())
    grupos: dict[tuple[Any, Any], dict[str, Any]] = {}
    suporte_total = 0.0

    for row in rows:
        hist_norm = str(row['descricao_norm'] or '').strip()
        if not hist_norm:
            continue
        tokens_hist = set(hist_norm.split())
        inter = tokens_busca & tokens_hist
        if not inter:
            continue
        jacc = len(inter) / max(1, len(tokens_busca | tokens_hist))
        confirmacoes, correcoes, total, taxa = _feedback_metricas(row)
        peso = min(1.6, 0.72 + (confirmacoes * 0.08))
        penalidade = min(0.30, correcoes * 0.05)
        bonus_meio = 0.05 if meio_pagamento and str(row['meio_pagamento'] or '') == meio_pagamento else 0.0
        suporte = max(0.0, (jacc * peso * max(0.55, taxa)) - penalidade + bonus_meio)
        if suporte < 0.12:
            continue
        chave = (row['id_categoria_aplicada'], row['id_subcategoria_aplicada'])
        bucket = grupos.setdefault(chave, {
            'suporte': 0.0, 'evidencias': 0, 'confirmacoes': 0, 'correcoes': 0, 'melhor_suporte': 0.0
        })
        bucket['suporte'] += suporte
        bucket['evidencias'] += total
        bucket['confirmacoes'] += confirmacoes
        bucket['correcoes'] += correcoes
        bucket['melhor_suporte'] = max(bucket['melhor_suporte'], suporte)
        suporte_total += suporte

    if grupos and suporte_total > 0:
        (cat_id, sub_id), melhor = max(grupos.items(), key=lambda kv: kv[1]['suporte'])
        convergencia = melhor['suporte'] / suporte_total
        taxa = melhor['confirmacoes'] / max(1, melhor['confirmacoes'] + melhor['correcoes'])
        confianca = min(0.965, 0.48 + (melhor['suporte'] / max(1.0, suporte_total)) * 0.22 + min(0.14, melhor['confirmacoes'] * 0.018) + max(0.0, convergencia - 0.45) * 0.28 + max(0.0, taxa - 0.70) * 0.12)
        if melhor['melhor_suporte'] >= 0.16 and confianca >= 0.72:
            return _resultado_categoria(
                conn,
                cat_id,
                sub_id,
                confianca=confianca,
                fonte='feedback_similar',
                auto_aprovavel=bool(confianca >= 0.93 and convergencia >= 0.74 and melhor['evidencias'] >= 2 and melhor['correcoes'] <= 1),
                convergencia=convergencia,
                evidencias=melhor['evidencias'],
            )

    return {}


def sugerir_categoria_alta_confianca(conn, uid: int, descricao: str,
                                      valor_centavos: int,
                                      limiar: float = 0.95,
                                      meio_pagamento: str = '') -> dict:
    """Versão calibrada de sugestão de categoria com convergência e evidências.

    Prioriza consenso real antes de autoaprovar, para reduzir divergência entre
    canais e evitar autoaplicação em cima de um único match fraco.
    """
    if not descricao:
        return {}

    try:
        from services import _apply_regras
        regra_id, cat_id_r, sub_id_r = _apply_regras(conn, uid, descricao, '')
        if regra_id and cat_id_r:
            return _resultado_categoria(
                conn, cat_id_r, sub_id_r, confianca=1.0, fonte='regra',
                auto_aprovavel=True, convergencia=1.0, evidencias=1
            )
    except Exception as _e:
        _log.warning('[services_v21_additions] sugestao por regra: %s', _e)
        log.debug('[services_v21] sugerir_categoria_alta_confianca/regra: %s', _e)

    try:
        sugestao_feedback = _buscar_feedback_categorizacao(conn, uid, descricao, meio_pagamento=meio_pagamento)
        if sugestao_feedback:
            sugestao_feedback['auto_aprovavel'] = bool(
                sugestao_feedback.get('confianca', 0) >= limiar
                and sugestao_feedback.get('convergencia_categoria', 0) >= 0.74
                and sugestao_feedback.get('evidencias_categoria', 0) >= 2
            ) or bool(sugestao_feedback.get('auto_aprovavel'))
            return sugestao_feedback
    except Exception as _e:
        _log.warning('[services_v21_additions] feedback categorizacao: %s', _e)

    desc_norm = _re.sub(r'[^a-z0-9 ]', '', descricao.lower().strip())
    palavras_busca = set(p for p in desc_norm.split() if len(p) >= 3)
    if not palavras_busca:
        return {}

    try:
        resultados = conn.execute(
            """SELECT l.id_categoria, l.id_subcategoria, COUNT(*) AS freq, lower(l.descricao) AS desc_lower
               FROM lancamentos l
               WHERE l.usuario_id = ?
                 AND l.id_categoria IS NOT NULL
                 AND date(l.data_competencia) >= date('now','-365 day')
               GROUP BY l.id_categoria, l.id_subcategoria, lower(l.descricao)
               ORDER BY freq DESC
               LIMIT 360""",
            (uid,)
        ).fetchall()

        grupos: dict[tuple[Any, Any], dict[str, Any]] = {}
        suporte_total = 0.0
        for row in resultados:
            desc_hist = _re.sub(r'[^a-z0-9 ]', '', (row['desc_lower'] or '').lower())
            palavras_hist = set(p for p in desc_hist.split() if len(p) >= 3)
            if not palavras_hist:
                continue
            intersec = palavras_busca & palavras_hist
            if not intersec:
                continue
            jaccard = len(intersec) / max(1, len(palavras_busca | palavras_hist))
            freq = max(1, int(row['freq'] or 0))
            suporte = jaccard * min(1.7, 0.75 + (freq * 0.14))
            if suporte < 0.14:
                continue
            chave = (row['id_categoria'], row['id_subcategoria'])
            bucket = grupos.setdefault(chave, {'suporte': 0.0, 'freq_total': 0, 'evidencias': 0, 'melhor_suporte': 0.0})
            bucket['suporte'] += suporte
            bucket['freq_total'] += freq
            bucket['evidencias'] += 1
            bucket['melhor_suporte'] = max(bucket['melhor_suporte'], suporte)
            suporte_total += suporte

        if grupos and suporte_total > 0:
            (cat_id, sub_id), melhor = max(grupos.items(), key=lambda kv: kv[1]['suporte'])
            convergencia = melhor['suporte'] / suporte_total
            confianca = min(0.955, 0.42 + min(0.18, melhor['freq_total'] * 0.015) + max(0.0, convergencia - 0.45) * 0.34 + min(0.12, melhor['melhor_suporte'] * 0.12))
            if melhor['melhor_suporte'] >= 0.16 and confianca >= 0.66:
                return _resultado_categoria(
                    conn,
                    cat_id,
                    sub_id,
                    confianca=confianca,
                    fonte='historico',
                    auto_aprovavel=bool(confianca >= limiar and convergencia >= 0.72 and melhor['evidencias'] >= 2 and melhor['freq_total'] >= 3),
                    convergencia=convergencia,
                    evidencias=melhor['freq_total'],
                )
    except Exception as e:
        _log.warning('[services_v21_additions] historico categorizacao: %s', e)
        log.warning(f'[v21] sugerir_categoria_alta_confianca: {e}')

    return {}


def sugerir_operacao_financeira(conn, uid: int, descricao: str, *, fornecedor: str = '', valor_centavos: int = 0, limiar: float = 0.9, meio_atual: str = '') -> dict:
    texto = ' '.join([p for p in [descricao, fornecedor] if p]).strip()
    base = sugerir_contexto_operacional(conn, uid, texto, valor_centavos, meio_atual=meio_atual, limiar=limiar) or {}
    return {
        'sugestao_meio_pagamento': base.get('meio_pagamento_sugerido'),
        'rotulo_meio_pagamento': base.get('meio_nome_sugerido'),
        'periodicidade_recorrencia': base.get('periodicidade_recorrencia') or '',
        'debito_automatico': bool(base.get('debito_automatico')),
        'eh_transferencia': bool(base.get('possivel_transferencia')),
        'transferencia_motivo': 'Movimentação interna sugerida pelo histórico' if base.get('possivel_transferencia') else '',
        'conta_origem_sugerida': base.get('conta_origem_nome'),
        'confianca_operacional': base.get('confianca_operacional') or 0.0,
        'fonte_operacional': base.get('fonte_operacional') or '',
        'fonte_transferencia': 'historico' if base.get('possivel_transferencia') else '',
        'auto_aplicar_operacional': bool(base.get('auto_aprovavel_operacional')),
        'convergencia_operacional': base.get('convergencia_operacional') or 0.0,
        'evidencias_operacionais': int(base.get('evidencias_operacionais') or 0),
        **base,
    }


def _percentual_explicavel(valor: Any) -> int:
    try:
        return max(0, min(100, int(round(float(valor or 0.0) * 100))))
    except (requests.exceptions.RequestException, ConnectionError, TimeoutError):
        return 0


def _rotulo_fonte_categoria(fonte: str) -> str:
    mapa = {
        'regra': 'Regra manual',
        'feedback_exato': 'Aprendizado confirmado',
        'feedback_similar': 'Aprendizado similar',
        'historico': 'Histórico',
        'aprendizado': 'Aprendizado',
        'ia': 'IA',
        'ocr': 'OCR',
        'telegram': 'Telegram',
        'lancar_texto': 'Texto',
        'quick': 'Lançar Rápido',
    }
    return mapa.get(str(fonte or '').strip(), 'Sugestão')


def _rotulo_fonte_operacional(fonte: str) -> str:
    mapa = {
        'feedback_operacional_exato': 'Aprendizado operacional confirmado',
        'feedback_operacional_similar': 'Aprendizado operacional similar',
        'historico': 'Histórico operacional',
        'texto': 'Padrão textual',
        'telegram': 'Telegram',
        'ocr': 'OCR',
        'quick': 'Lançar Rápido',
    }
    return mapa.get(str(fonte or '').strip(), 'Sugestão operacional')


def construir_meta_categoria(sug: dict | None) -> dict:
    sug = sug or {}
    if not sug.get('id_categoria'):
        return {}
    confianca_pct = _percentual_explicavel(sug.get('confianca'))
    convergencia_pct = _percentual_explicavel(sug.get('convergencia_categoria'))
    evidencias = int(sug.get('evidencias_categoria') or 0)
    auto = bool(sug.get('auto_aprovavel'))
    origem = _rotulo_fonte_categoria(sug.get('fonte_categoria'))
    estado = 'autoaprovavel' if auto else 'sugerida'
    resumo = origem
    if confianca_pct:
        resumo += f' · {confianca_pct}%'
    if convergencia_pct:
        resumo += f' · convergência {convergencia_pct}%'
    if evidencias:
        resumo += f' · {evidencias} evid.'
    return {
        'origem': str(sug.get('fonte_categoria') or ''),
        'origem_label': origem,
        'estado': estado,
        'estado_label': 'Autoaprovável' if auto else 'Sugerida',
        'estado_curto': 'Auto' if auto else 'Sugestão',
        'icone': 'bi-magic' if auto else 'bi-cpu-fill',
        'tone': 'success' if auto else ('brand' if str(sug.get('fonte_categoria') or '') == 'ia' else ('purple' if str(sug.get('fonte_categoria') or '') == 'aprendizado' else ('info' if str(sug.get('fonte_categoria') or '') == 'regra' else 'neutral'))),
        'confianca_pct': confianca_pct,
        'convergencia_pct': convergencia_pct,
        'evidencias': evidencias,
        'resumo': resumo,
    }


def construir_meta_operacional(op: dict | None) -> dict:
    op = op or {}
    if not any([op.get('meio_pagamento_sugerido'), op.get('periodicidade_recorrencia'), op.get('debito_automatico'), op.get('possivel_transferencia')]):
        return {}
    confianca_pct = _percentual_explicavel(op.get('confianca_operacional'))
    convergencia_pct = _percentual_explicavel(op.get('convergencia_operacional'))
    evidencias = int(op.get('evidencias_operacionais') or 0)
    auto = bool(op.get('auto_aprovavel_operacional') or op.get('auto_aplicar_operacional'))
    origem = _rotulo_fonte_operacional(op.get('fonte_operacional'))
    estado = 'autoaplicavel' if auto else 'sugerida'
    resumo = origem
    if confianca_pct:
        resumo += f' · {confianca_pct}%'
    if convergencia_pct:
        resumo += f' · convergência {convergencia_pct}%'
    if evidencias:
        resumo += f' · {evidencias} evid.'
    if op.get('possivel_transferencia'):
        resumo += ' · possível transferência'
    return {
        'origem': str(op.get('fonte_operacional') or ''),
        'origem_label': origem,
        'estado': estado,
        'estado_label': 'Autoaplicável' if auto else 'Sugerida',
        'estado_curto': 'Auto' if auto else 'Sugestão',
        'icone': 'bi-arrow-left-right' if op.get('possivel_transferencia') else ('bi-magic' if auto else 'bi-sliders2'),
        'tone': 'warning' if op.get('possivel_transferencia') else ('success' if auto else ('purple' if str(op.get('fonte_operacional') or '') in {'aprendizado','feedback'} else ('brand' if str(op.get('fonte_operacional') or '') == 'ia' else 'neutral'))),
        'confianca_pct': confianca_pct,
        'convergencia_pct': convergencia_pct,
        'evidencias': evidencias,
        'resumo': resumo,
        'transferencia': bool(op.get('possivel_transferencia')),
    }




def resumir_meta_para_texto(meta: dict | None = None) -> str:
    meta = meta or {}
    if not meta:
        return ''
    partes = []
    if meta.get('origem_label'):
        partes.append(str(meta.get('origem_label')))
    if meta.get('estado_label'):
        partes.append(str(meta.get('estado_label')))
    if meta.get('confianca_pct'):
        partes.append(f"{meta.get('confianca_pct')}%")
    if meta.get('convergencia_pct'):
        partes.append(f"conv. {meta.get('convergencia_pct')}%")
    if meta.get('evidencias'):
        partes.append(f"{int(meta.get('evidencias') or 0)} evid.")
    if meta.get('transferencia'):
        partes.append('possível transferência')
    return ' · '.join([p for p in partes if p])


def construir_linhas_meta_texto(meta_categoria: dict | None = None, meta_operacional: dict | None = None) -> list[str]:
    linhas = []
    resumo_cat = resumir_meta_para_texto(meta_categoria)
    resumo_op = resumir_meta_para_texto(meta_operacional)
    if resumo_cat:
        linhas.append(f"🧠 Categoria: {resumo_cat}")
    if resumo_op:
        linhas.append(f"⚙️ Operacional: {resumo_op}")
    return linhas

def construir_meta_sugestao(cat: dict | None = None, op: dict | None = None) -> dict:
    meta_categoria = construir_meta_categoria(cat)
    meta_operacional = construir_meta_operacional(op)
    status = 'neutra'
    if meta_categoria.get('estado') == 'autoaprovavel' or meta_operacional.get('estado') == 'autoaplicavel':
        status = 'autoaplicavel'
    elif meta_categoria or meta_operacional:
        status = 'sugerida'
    return {
        'meta_categoria': meta_categoria,
        'meta_operacional': meta_operacional,
        'status_inteligencia': status,
    }
