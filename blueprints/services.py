import calendar
import hashlib
import logging
import re
import regex
import pandas as pd
import sqlite3
from datetime import datetime, date, timedelta
from typing import Any, Dict, List, Optional, Tuple

_log = logging.getLogger(__name__)


# =============================================================================
# DINHEIRO EM CENTAVOS
# =============================================================================

def _parse_centavos(value: Any, default: int = 0) -> int:
    """Parseia valores monetários e retorna **centavos (int)**.

    Aceita exemplos:
    - "1234.56"
    - "1.234,56"
    - "R$ 1.234,56"
    - "-10,5"
    - 1234.56
    """
    from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

    if value is None:
        return int(default)

    if isinstance(value, bool):
        return int(default)

    if isinstance(value, (int, float)):
        try:
            d = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            return int((d * 100).to_integral_value(rounding=ROUND_HALF_UP))
        except (ValueError, TypeError):
            _log.warning('[services] Erro silencioso em: return int((d * 100).to_integral_value(rounding=RO')
            return int(default)

    s = str(value).strip()
    if not s:
        return int(default)

    # Mantém apenas dígitos, sinais e separadores (inclui parênteses para negativos)
    s = re.sub(r"[^0-9,\.\-\(\)]", "", s)
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1]

    # Decide separador decimal
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            # 1.234,56 -> 1234.56
            s = s.replace(".", "").replace(",", ".")
        else:
            # 1,234.56 -> 1234.56
            s = s.replace(",", "")
    else:
        if "," in s:
            s = s.replace(".", "").replace(",", ".")

    try:
        d = Decimal(s).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        c = int((d * 100).to_integral_value(rounding=ROUND_HALF_UP))
        return -c if neg else c
    except (InvalidOperation, ValueError):
        _log.warning('[services] Erro silencioso em: return -c if neg else c')
        return int(default)


def _centavos_to_reais(centavos: Any, default: float = 0.0) -> float:
    try:
        if centavos is None:
            return float(default)
        return float(int(centavos)) / 100.0
    except (ValueError, TypeError):
        _log.warning('[services] Erro silencioso em: return float(int(centavos)) / 100.0')
        return float(default)


def _centavos_to_str(centavos: Any, default: str = "0.00") -> str:
    try:
        return f"{_centavos_to_reais(centavos, 0.0):.2f}"
    except Exception:  # TODO: narrow exception type
        _log.warning('[services] Erro silencioso em: return f{_centavos_to_reais(centavos, 0.0):.2f}')
        return default

def _parse_float(value: Any, default: float = 0.0) -> float:
    """Compatibilidade: retorna float para usos não persistidos."""
    try:
        return _centavos_to_reais(_parse_centavos(value, int(round(float(default) * 100))), float(default))
    except (ValueError, TypeError):
        _log.warning('[services] Erro silencioso em: return _centavos_to_reais(_parse_centavos(value, i')
        return float(default)

def _parse_decimal(value: Any, default: float = 0.0, *, max_decimals: int = 6) -> float:
    """Parseia decimal com locale BR/EN preservando mais casas que dinheiro.

    Aceita exemplos:
    - "0,4923"
    - "0.4923"
    - "1.234,5678"
    - 18.5
    """
    from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

    if value is None or value == '':
        return float(default)
    if isinstance(value, bool):
        return float(default)
    if isinstance(value, (int, float)):
        try:
            return float(value)
        except (ValueError, TypeError):
            return float(default)

    s = str(value).strip()
    if not s:
        return float(default)
    s = re.sub(r"[^0-9,\.\-\(\)]", "", s)
    neg = False
    if s.startswith('(') and s.endswith(')'):
        neg = True
        s = s[1:-1]
    if ',' in s and '.' in s:
        if s.rfind(',') > s.rfind('.'):
            s = s.replace('.', '').replace(',', '.')
        else:
            s = s.replace(',', '')
    elif ',' in s:
        s = s.replace('.', '').replace(',', '.')

    try:
        q = Decimal('1').scaleb(-int(max(0, max_decimals)))
        d = Decimal(s).quantize(q, rounding=ROUND_HALF_UP)
        out = float(d)
        return -out if neg else out
    except (InvalidOperation, ValueError):
        return float(default)

def _normalizar_valor_por_categoria(conn: sqlite3.Connection, id_categoria: Any, valor_centavos: int) -> int:
    if id_categoria in (None, "", "None"):
        return int(valor_centavos or 0)
    cat = conn.execute("SELECT tipo FROM categorias WHERE id = ?", (id_categoria,)).fetchone()
    if not cat:
        return int(valor_centavos or 0)
    tipo = cat["tipo"]
    v = int(valor_centavos or 0)
    if tipo == "Despesa" and v > 0:
        return -v
    if tipo == "Receita" and v < 0:
        return abs(v)
    return v

def _conta_id_from_meio(meio_pagamento: str) -> Optional[int]:
    if meio_pagamento and meio_pagamento.startswith("conta_"):
        try: return int(meio_pagamento.split("_", 1)[1])
        except ValueError: return None
    return None

def _cartao_id_from_meio(meio_pagamento: str) -> Optional[int]:
    if meio_pagamento and meio_pagamento.startswith("cartao_"):
        try: return int(meio_pagamento.split("_", 1)[1])
        except ValueError: return None
    return None

def _ajustar_saldo_conta(conn: sqlite3.Connection, conta_id: int, delta_centavos: int, usuario_id: int) -> None:
    conn.execute(
        "UPDATE contas SET saldo_atual = COALESCE(saldo_atual,0) + ? WHERE id = ? AND usuario_id = ?",
        (int(delta_centavos or 0), conta_id, usuario_id),
    )

def _safe_ymd(value: Any) -> Optional[str]:
    """Converte qualquer valor para string 'YYYY-MM-DD' ou None.

    Nunca persiste string suja ou None inesperado no banco:
    - Se value é None/vazio -> retorna None
    - Se value não pode ser parseado -> retorna None (nunca salva lixo)
    """
    if not value:
        return None
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d").strftime("%Y-%m-%d")
    except Exception:  # TODO: narrow exception type
        _log.warning('[services] Erro silencioso em: return datetime.strptime(str(value).strip(), %Y-%m')
        return None

def _ym_from_date(value: str) -> str:
    try: return datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m")
    except Exception:  # TODO: narrow exception type
        return value[:7]

def _month_last_day(year: int, month: int) -> int:
    return calendar.monthrange(year, month)[1]

def _add_months(ymd: str, months: int) -> str:
    d = datetime.strptime(ymd, "%Y-%m-%d").date()
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    day = min(d.day, _month_last_day(y, m))
    return date(y, m, day).strftime("%Y-%m-%d")

def _ym_add(year: int, month: int, delta_months: int) -> Tuple[int, int]:
    total = year * 12 + (month - 1) + int(delta_months)
    return total // 12, total % 12 + 1

def _card_due_date_from_closing(closing_date: date, dia_fechamento: int, dia_vencimento: int) -> date:
    dia_fechamento = int(dia_fechamento or 1)
    dia_vencimento = int(dia_vencimento or 10)
    if dia_vencimento > dia_fechamento:
        y, m = closing_date.year, closing_date.month
    else:
        y, m = _ym_add(closing_date.year, closing_date.month, 1)
    dia_ok = min(dia_vencimento, _month_last_day(y, m))
    return date(y, m, dia_ok)

def _calcular_ano_mes_fatura(data_competencia_ymd: str, dia_fechamento: int, dia_vencimento: int) -> str:
    """Retorna o **mês de vencimento** (YYYY-MM) da compra (fatura)."""
    try:
        compra = datetime.strptime(data_competencia_ymd, "%Y-%m-%d").date()
    except Exception:  # TODO: narrow exception type
        _log.warning('[services] Erro silencioso em: compra = datetime.strptime(data_competencia_ymd, %')
        return _ym_from_date(data_competencia_ymd)

    fechamento_this = date(compra.year, compra.month, min(int(dia_fechamento or 1), _month_last_day(compra.year, compra.month)))
    if compra <= fechamento_this:
        fechamento = fechamento_this
    else:
        ny, nm = _ym_add(compra.year, compra.month, 1)
        fechamento = date(ny, nm, min(int(dia_fechamento or 1), _month_last_day(ny, nm)))

    venc = _card_due_date_from_closing(fechamento, dia_fechamento, dia_vencimento)
    return venc.strftime("%Y-%m")


def _calcular_ano_mes_ciclo(data_competencia_ymd: str, dia_fechamento: int) -> str:
    """Retorna o **mês do ciclo** (YYYY-MM) em que a compra entra."""
    try:
        compra = datetime.strptime(data_competencia_ymd, "%Y-%m-%d").date()
    except Exception:  # TODO: narrow exception type
        _log.warning('[services] Erro silencioso em: compra = datetime.strptime(data_competencia_ymd, %')
        return _ym_from_date(data_competencia_ymd)

    dia_f = int(dia_fechamento or 1)
    fechamento_this = date(compra.year, compra.month, min(dia_f, _month_last_day(compra.year, compra.month)))
    if compra <= fechamento_this:
        return fechamento_this.strftime("%Y-%m")

    ny, nm = _ym_add(compra.year, compra.month, 1)
    fechamento_next = date(ny, nm, min(dia_f, _month_last_day(ny, nm)))
    return fechamento_next.strftime("%Y-%m")

def _norm_text(s: Any) -> str:
    try: s = str(s or "")
    except Exception:  # TODO: narrow exception type
        return ""
    s = s.strip().lower()
    for ch in ["\n", "\r", "\t"]: s = s.replace(ch, " ")
    while "  " in s: s = s.replace("  ", " ")
    return s

def _sha256(s: str) -> str:
    """SHA-256 para deduplicação de transações (SHA-1 é criptograficamente fraco desde 2017)."""
    return hashlib.sha256(s.encode("utf-8", "ignore")).hexdigest()

# Alias mantido para compatibilidade
_sha1 = _sha256

def _fingerprint(usuario_id: int, meio_pagamento: str, data_ymd: str, valor_centavos: int, descricao: str) -> str:
    base = f"{usuario_id}|{meio_pagamento}|{_safe_ymd(data_ymd)}|{int(valor_centavos or 0)}|{_norm_text(descricao)}"
    return _sha256(base)

def _apply_regras(conn: sqlite3.Connection, usuario_id: int, descricao: str, cliente_fornecedor: Optional[str] = None) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    alvo_desc, alvo_forn = _norm_text(descricao), _norm_text(cliente_fornecedor)
    regras = conn.execute(
        "SELECT id, campo, operador, padrao, id_categoria, id_subcategoria FROM regras_categorizacao WHERE usuario_id = ? AND COALESCE(ativo,1)=1 ORDER BY prioridade ASC, id ASC",
        (usuario_id,)
    ).fetchall()

    for r in regras:
        campo, operador, padrao = str(r["campo"] or "descricao"), str(r["operador"] or "contains"), _norm_text(r["padrao"] or "")
        if not padrao: continue
        alvo = alvo_desc if campo == "descricao" else alvo_forn
        if not alvo: continue
        
        ok = False
        try:
            if operador == "contains": ok = padrao in alvo
            elif operador == "startswith": ok = alvo.startswith(padrao)
            elif operador == "regex":
                try:
                    _pat = r["padrao"] or ""
                    if len(_pat) > 200:
                        ok = False
                    else:
                        ok = bool(regex.search(_pat, alvo, flags=regex.IGNORECASE, timeout=0.05))
                except regex.TimeoutError:
                    _log.warning('[services] Erro silencioso em: ok = bool(regex.search(_pat, alvo, flags=regex.IGN')
                    ok = False

        except Exception:  # TODO: narrow exception type
            ok = False
        
        if ok: return int(r["id"]), (int(r["id_categoria"]) if r["id_categoria"] is not None else None), (int(r["id_subcategoria"]) if r["id_subcategoria"] is not None else None)
    return None, None, None

# =============================================================================
# HEURÍSTICAS INTELIGENTES (sem IA externa)
# =============================================================================

def _sugerir_categoria_por_historico(conn, uid: int, descricao: str, valor_centavos: int) -> dict:
    """Sugere categoria com base no histórico do usuário para descrições similares."""
    if not descricao or not descricao.strip():
        return {}
    
    import re as _re
    desc_norm = _re.sub(r'[^a-z0-9 ]', '', descricao.lower().strip())
    palavras = [p for p in desc_norm.split() if len(p) >= 3]
    if not palavras:
        return {}
    
    try:
        resultados = conn.execute(
            """SELECT l.id_categoria, c.nome AS cat_nome,
                      COUNT(*) AS freq,
                      lower(l.descricao) AS desc_lower
               FROM lancamentos l
               JOIN categorias c ON c.id = l.id_categoria
               WHERE l.usuario_id = ?
                 AND l.id_categoria IS NOT NULL
                 AND date(l.data_competencia) >= date('now','-180 day')
               GROUP BY l.id_categoria, lower(l.descricao)
               ORDER BY freq DESC LIMIT 200""",
            (uid,)
        ).fetchall()
        
        melhor_id = None
        melhor_nome = None
        melhor_score = 0.0
        
        for row in resultados:
            desc_hist = _re.sub(r'[^a-z0-9 ]', '', (row['desc_lower'] or '').lower())
            palavras_hist = set(p for p in desc_hist.split() if len(p) >= 3)
            palavras_busca = set(palavras)
            
            if not palavras_hist:
                continue
            
            intersec = palavras_busca & palavras_hist
            if not intersec:
                continue
            
            jaccard = len(intersec) / len(palavras_busca | palavras_hist)
            score = jaccard * min(1.0, row['freq'] / 5.0)
            
            if score > melhor_score:
                melhor_score = score
                melhor_id = row['id_categoria']
                melhor_nome = row['cat_nome']
        
        if melhor_id and melhor_score >= 0.15:
            return {
                'id_categoria': melhor_id,
                'nome_categoria': melhor_nome,
                'confianca': round(melhor_score, 2)
            }
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as _e:
        _log.debug("[services] _sugerir_categoria_por_historico uid=%s: %s", uid, _e)
    return {}


def _detectar_recorrentes_suspeitos(conn, uid: int, meses: int = 3) -> list:
    """Detecta lançamentos mensais constantes, ignorando os já cadastrados."""
    try:
        from datetime import date
        hoje = date.today().strftime('%Y-%m')
        
        rows = conn.execute(
            """SELECT descricao, valor, COUNT(DISTINCT strftime('%Y-%m', data_competencia)) AS meses_distintos,
                      MIN(strftime('%Y-%m', data_competencia)) AS primeiro,
                      MAX(strftime('%Y-%m', data_competencia)) AS ultimo
               FROM lancamentos
               WHERE usuario_id = ?
                 AND valor < 0
                 AND date(data_competencia) >= date('now', ? || ' months')
               GROUP BY descricao, valor
               HAVING meses_distintos >= ?""",
            (uid, f'-{meses}', meses)
        ).fetchall()
        
        assinaturas = [r[0].lower().strip() for r in conn.execute("SELECT descricao FROM recorrentes WHERE usuario_id = ? AND COALESCE(ativo,1)=1", (uid,)).fetchall() if r[0]]
        
        suspeitos = []
        for row in rows:
            desc_lower = (row['descricao'] or '').lower().strip()
            # FIX UX-005: Permite match parcial para evitar que 'Netflix *1/1' seja sugerido se 'Netflix' já for assinatura.
            is_cadastrado = any((ass in desc_lower) or (desc_lower in ass) for ass in assinaturas)
            
            if not is_cadastrado:
                suspeitos.append({
                    'descricao': row['descricao'],
                    'valor_centavos': row['valor'],
                    'meses_detectados': row['meses_distintos'],
                })
        return suspeitos
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as _e:
        _log.warning("[services] _detectar_recorrentes_suspeitos uid=%s: %s", uid, _e)
        return []


def _score_saude_financeira(receitas: float, despesas: float, reserva_atual: float,
                             reserva_alvo: float, metas_ativas: int) -> dict:
    """Calcula score de saúde financeira (0-100) com base nos KPIs."""
    score = 0
    dicas = []
    
    if receitas > 0:
        taxa = (receitas - despesas) / receitas * 100
        if taxa >= 20:
            score += 40
        elif taxa >= 10:
            score += 25
            dicas.append("💡 Tente aumentar sua poupança para 20%+ do salário.")
        elif taxa >= 0:
            score += 10
            dicas.append("⚠️ Suas despesas estão consumindo quase toda sua renda.")
        else:
            score += 0
            dicas.append("🚨 Você está gastando mais do que ganha este mês!")
    else:
        dicas.append("📥 Registre suas receitas para calcular a taxa de poupança.")
    
    if reserva_alvo > 0:
        pct_reserva = min(reserva_atual / reserva_alvo * 100, 100)
        if pct_reserva >= 100:
            score += 35
        elif pct_reserva >= 50:
            score += 20
            dicas.append("🛟 Sua reserva está na metade. Continue poupando!")
        elif pct_reserva >= 25:
            score += 10
            dicas.append("🛟 Construa sua reserva de emergência como prioridade.")
        else:
            score += 0
            dicas.append("🛟 Você não tem reserva de emergência. Comece hoje!")
    else:
        score += 15
        dicas.append("🎯 Configure a meta de reserva em Preferências.")
    
    if metas_ativas >= 3:
        score += 25
    elif metas_ativas >= 1:
        score += 15
        dicas.append("🎯 Cadastre mais metas financeiras para se motivar.")
    else:
        score += 0
        dicas.append("🎯 Sem metas cadastradas. Defina objetivos financeiros!")
    
    if score >= 80:
        nivel = 'Ótimo'
        cor = '#3fb950'
    elif score >= 55:
        nivel = 'Bom'
        cor = '#d29922'
    elif score >= 30:
        nivel = 'Atenção'
        cor = '#f0883e'
    else:
        nivel = 'Crítico'
        cor = '#f85149'
    
    return {'score': score, 'nivel': nivel, 'cor': cor, 'dicas': dicas}


# ══════════════════════════════════════════════════════════════════════════
# v26: Funções analíticas novas
# ══════════════════════════════════════════════════════════════════════════

def detectar_assinaturas_ativas(conn, uid: int, meses: int = 3) -> list:
    from datetime import date
    hoje = date.today()
    # BUG-021 FIX: cálculo correto de data de início N meses atrás
    _ini_total_meses = hoje.year * 12 + (hoje.month - 1) - meses
    inicio = f"{_ini_total_meses // 12}-{(_ini_total_meses % 12) + 1:02d}-01"
    rows = conn.execute(
        """
        SELECT descricao, valor, COUNT(DISTINCT strftime('%Y-%m', data_competencia)) AS meses_count,
               MAX(data_competencia) AS ultima_data, id_categoria
        FROM lancamentos
        WHERE usuario_id = ? AND valor < 0
          AND data_competencia >= ?
          AND COALESCE(realizado,'SIM') = 'SIM'
        GROUP BY LOWER(TRIM(descricao)), valor
        HAVING meses_count >= ?
        ORDER BY ABS(valor) DESC
        LIMIT 30
        """,
        (uid, inicio, max(2, meses - 1))
    ).fetchall()
    return [dict(r) for r in rows]


def detectar_cobranças_duplicadas(conn, uid: int, dias: int = 90) -> list:
    from datetime import date, timedelta
    inicio = (date.today() - timedelta(days=dias)).isoformat()
    rows = conn.execute(
        """
        SELECT a.id AS id_a, b.id AS id_b,
               a.descricao, a.valor,
               a.data_competencia AS data_a,
               b.data_competencia AS data_b,
               ABS(julianday(a.data_competencia) - julianday(b.data_competencia)) AS diff_dias
        FROM lancamentos a
        JOIN lancamentos b ON (
            b.usuario_id = a.usuario_id
            AND b.id > a.id
            AND b.valor = a.valor
            AND ABS(julianday(a.data_competencia) - julianday(b.data_competencia)) <= 3
            AND LOWER(TRIM(a.descricao)) = LOWER(TRIM(b.descricao))
        )
        WHERE a.usuario_id = ?
          AND a.data_competencia >= ?
          AND a.valor < 0
        ORDER BY a.data_competencia DESC
        LIMIT 20
        """,
        (uid, inicio)
    ).fetchall()
    return [dict(r) for r in rows]


def prever_fechamento_mes(conn, uid: int, mes_ym: str, casa_id=None) -> dict:
    from datetime import date, datetime
    import calendar
    try:
        ano, mes = int(mes_ym[:4]), int(mes_ym[5:7])
        hoje = date.today()
        total_dias = calendar.monthrange(ano, mes)[1]
        dias_decorridos = min(hoje.day, total_dias) if (hoje.year == ano and hoje.month == mes) else total_dias

        if casa_id:
            where_vis = "(usuario_id = ? OR (compartilhada = 1 AND casa_id = ?))"
            params_vis = [uid, str(casa_id), mes_ym]
        else:
            where_vis = "usuario_id = ?"
            params_vis = [uid, mes_ym]

        row = conn.execute(
            f"""SELECT
                COALESCE(SUM(CASE WHEN valor > 0 THEN valor ELSE 0 END), 0) AS rec,
                COALESCE(SUM(CASE WHEN valor < 0 THEN ABS(valor) ELSE 0 END), 0) AS desp
               FROM lancamentos
               WHERE {where_vis}
                 AND strftime('%Y-%m', data_competencia) = ?""",
            params_vis
        ).fetchone()

        rec_atual = float(row["rec"] or 0) / 100
        desp_atual = float(row["desp"] or 0) / 100

        fator = total_dias / max(1, dias_decorridos)
        desp_projetada = desp_atual * fator
        rec_projetada = rec_atual * fator
        saldo_projetado = rec_projetada - desp_projetada

        return {
            "dias_decorridos": dias_decorridos,
            "total_dias": total_dias,
            "pct_mes": round(dias_decorridos / max(1, total_dias) * 100, 1),  # BUG-009 FIX
            "desp_atual": desp_atual,
            "rec_atual": rec_atual,
            "desp_projetada": round(desp_projetada, 2),
            "rec_projetada": round(rec_projetada, 2),
            "saldo_projetado": round(saldo_projetado, 2),
        }
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, ValueError, TypeError) as _e:
        _log.warning("[services] prever_fechamento_mes uid=%s mes=%s: %s", uid, mes_ym, _e)
        return {}


def calcular_fluxo_caixa_90dias(conn, uid: int) -> list:
    """
    Projeta o fluxo de caixa semana a semana pelos próximos 90 dias
    baseado nos recorrentes cadastrados.
    """
    from datetime import date, timedelta
    import calendar
    hoje = date.today()
    semanas = []
    try:
        # FIX DB-004: Colunas corrigidas para corresponder à estrutura real da tabela 'recorrentes'
        recorrentes = conn.execute(
            """SELECT descricao, valor, dia_vencimento
               FROM recorrentes WHERE usuario_id = ? AND COALESCE(ativo,1)=1""",
            (uid,)
        ).fetchall()

        # Saldo atual de contas
        row_saldo = conn.execute(
            "SELECT COALESCE(SUM(saldo_atual),0) AS total FROM contas WHERE usuario_id = ?",
            (uid,)
        ).fetchone()
        saldo_corrente = float(row_saldo["total"] or 0) / 100

        for w in range(13):  # 13 semanas = ~90 dias
            inicio_sem = hoje + timedelta(weeks=w)
            fim_sem = inicio_sem + timedelta(days=6)
            entradas = saidas = 0.0
            
            for rec in recorrentes:
                try:
                    dia_v = int(rec["dia_vencimento"] or 1)
                    # Verifica dia a dia dentro da semana em análise se ocorre um vencimento
                    for d in range(7):
                        curr_date = inicio_sem + timedelta(days=d)
                        dia_real = min(dia_v, calendar.monthrange(curr_date.year, curr_date.month)[1])
                        if curr_date.day == dia_real:
                            v = float(rec["valor"] or 0) / 100
                            if v > 0:
                                entradas += v
                            else:
                                saidas += abs(v)
                except (ValueError, TypeError) as _e:
                    _log.warning("[services] calcular_fluxo_caixa_90dias rec=%s semana=%s: %s", dict(rec), w, _e)
                    
            saldo_corrente = saldo_corrente + entradas - saidas
            semanas.append({
                "semana": w + 1,
                "inicio": inicio_sem.isoformat(),
                "fim": fim_sem.isoformat(),
                "entradas": round(entradas, 2),
                "saidas": round(saidas, 2),
                "saldo_projetado": round(saldo_corrente, 2),
            })
    except (ValueError, TypeError) as e:
        import logging
        logging.getLogger(__name__).error(f"Erro no fluxo de caixa 90d: {e}")
        pass
    return semanas


def salvar_score_historico(conn, uid: int, mes_ym: str,
                           score: int, nivel: str,
                           receitas_centavos: int = 0, despesas_centavos: int = 0) -> None:
    """Persiste score de saúde financeira no histórico.

    IMPORTANTE: receitas_centavos e despesas_centavos já devem estar em centavos (int).
    FIX BUG-SCORE-001: Corrigida conversão dupla — o chamador (dashboard.py) já
    convertia reais→centavos e esta função multiplicava por 100 novamente,
    resultando em valores 100× maiores que o real.
    """
    try:
        conn.execute(
            """INSERT INTO score_historico (usuario_id, ano_mes, score, nivel, receitas, despesas)
               VALUES (?,?,?,?,?,?)
               ON CONFLICT(usuario_id, ano_mes) DO UPDATE SET
               score=excluded.score, nivel=excluded.nivel,
               receitas=excluded.receitas, despesas=excluded.despesas""",
            (uid, mes_ym, score, nivel, int(receitas_centavos), int(despesas_centavos))
        )
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, ValueError, TypeError) as _e:
        _log.warning("[services] salvar_score_historico uid=%s mes=%s: %s", uid, mes_ym, _e)


def get_score_historico(conn, uid: int, meses: int = 12) -> list:
    try:
        rows = conn.execute(
            """SELECT ano_mes, score, nivel FROM score_historico
               WHERE usuario_id = ?
               ORDER BY ano_mes DESC LIMIT ?""",
            (uid, meses)
        ).fetchall()
        return [dict(r) for r in reversed(rows)]
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as _e:
        _log.warning("[services] get_score_historico uid=%s: %s", uid, _e)
        return []