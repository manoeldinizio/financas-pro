from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, List, Optional

from database import registrar_fallback_schema
from services import _safe_ymd, _calcular_ano_mes_fatura
import requests

_log = logging.getLogger(__name__)

_EXPECTED_COLUMNS: dict[str, set[str]] = {
    'implantacao_inicial': {'data_base', 'conta_principal_id', 'etapa_contas_concluida'},
    'implantacao_contas_snapshot': {'conta_nome', 'saldo_disponivel', 'is_principal'},
    'implantacao_cartoes_snapshot': {'cartao_nome', 'mes_fatura_aberta', 'limite_utilizado', 'fatura_aberta'},
    'implantacao_recorrentes_snapshot': {'descricao', 'valor', 'frequencia', 'meio_label', 'status_mes', 'data_base'},
    'implantacao_financiamentos_snapshot': {'nome', 'data_base', 'saldo_devedor_snapshot', 'status'},
    'implantacao_consorcios_snapshot': {'nome', 'data_base', 'parcela_atual', 'valor_credito', 'status'},
    'implantacao_dividas_snapshot': {'descricao', 'saldo_devedor', 'status', 'data_base'},
    'implantacao_patrimonio_snapshot': {'tipo', 'descricao', 'valor_referencia', 'acumulado', 'data_base'},
}


def table_cols(conn: sqlite3.Connection, table: str, *, contexto: str = 'schema') -> set[str]:
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        cols = {str(r['name']) for r in rows}
        expected = _EXPECTED_COLUMNS.get(table)
        if expected and cols:
            missing = sorted(expected - cols)
            if missing:
                registrar_fallback_schema(
                    f'{contexto}:{table}:{"|".join(missing)}',
                    f'Fallback de schema antigo em {table}: colunas ausentes {", ".join(missing)}',
                )
        return cols
    except Exception as e:
        _log.warning('[implantacao] table_cols %s: %s', table, e)
        return set()


def snapshot_cols(conn: sqlite3.Connection, table: str, *, contexto: str = 'implantacao') -> set[str]:
    return table_cols(conn, table, contexto=contexto)


def mes_base_implantacao(conn: sqlite3.Connection, uid: int, *, contexto: str = 'implantacao') -> Optional[str]:
    try:
        cols = table_cols(conn, 'implantacao_inicial', contexto=contexto)
        if 'data_base' not in cols:
            return None
        row = conn.execute(
            'SELECT data_base FROM implantacao_inicial WHERE usuario_id = ?',
            (uid,),
        ).fetchone()
        raw = str((row['data_base'] if row and 'data_base' in row.keys() else '') or '')[:10]
        return raw[:7] if len(raw) >= 7 else None
    except Exception as e:
        _log.warning('[implantacao] mes_base uid=%s: %s', uid, e)
        return None


def competencia_snapshot_cartao(snapshot: dict | sqlite3.Row | None, *, data_base: str | None = None, dia_fechamento: int | None = None, dia_vencimento: int | None = None, contexto: str = 'implantacao:cartoes') -> str:
    data = dict(snapshot) if snapshot is not None and not isinstance(snapshot, dict) else (snapshot or {})
    raw = str((data or {}).get('mes_fatura_aberta') or '').strip()[:7]
    if len(raw) == 7 and raw[4] == '-':
        return raw
    registrar_fallback_schema(
        f'{contexto}:mes_fatura_aberta',
        'Fallback de schema antigo em implantacao_cartoes_snapshot: competência da fatura recalculada por ausência de mes_fatura_aberta válido.',
    )
    base = _safe_ymd((data or {}).get('data_base') or data_base) or ''
    if not base:
        return ''
    try:
        return _calcular_ano_mes_fatura(base, int(dia_fechamento or 1), int(dia_vencimento or 10))
    except (requests.exceptions.RequestException, ConnectionError, TimeoutError):
        return base[:7]


def cartoes_snapshot_map(conn: sqlite3.Connection, uid: int, *, contexto: str = 'implantacao:cartoes-map') -> Dict[int, dict]:
    try:
        cols = snapshot_cols(conn, 'implantacao_cartoes_snapshot', contexto=contexto)
        if 'cartao_id' not in cols:
            return {}
        order_sql = 'date(data_base) DESC, id DESC' if 'data_base' in cols else 'id DESC'
        rows = conn.execute(
            f'SELECT * FROM implantacao_cartoes_snapshot WHERE usuario_id = ? ORDER BY {order_sql}',
            (uid,),
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    except Exception as e:
        _log.warning('[implantacao] cartoes_snapshot_map uid=%s: %s', uid, e)
        return {}

    out: Dict[int, dict] = {}
    for row in rows:
        data = dict(row)
        try:
            cartao_id = int(data.get('cartao_id') or 0)
        except (TypeError, ValueError):
            cartao_id = 0
        if cartao_id and cartao_id not in out:
            out[cartao_id] = data
    return out


def fatura_aberta_snapshot_cartao(snapshot: dict | sqlite3.Row | None, mes_ref: str, *, data_base: str | None = None, dia_fechamento: int | None = None, dia_vencimento: int | None = None, contexto: str = 'implantacao:fatura-aberta') -> int:
    if not snapshot:
        return 0
    mes_snapshot = competencia_snapshot_cartao(
        snapshot,
        data_base=data_base,
        dia_fechamento=dia_fechamento,
        dia_vencimento=dia_vencimento,
        contexto=contexto,
    )
    if not mes_snapshot or str(mes_ref or '')[:7] < mes_snapshot:
        return 0
    data = dict(snapshot) if snapshot is not None and not isinstance(snapshot, dict) else (snapshot or {})
    try:
        return max(0, int((data or {}).get('fatura_aberta') or 0))
    except (TypeError, ValueError):
        return 0


def total_faturas_implantadas_mes(conn: sqlite3.Connection, uid: int, mes_ref: str, *, contexto: str = 'implantacao:faturas') -> int:
    total = 0
    try:
        cols = snapshot_cols(conn, 'implantacao_cartoes_snapshot', contexto=contexto)
        if 'fatura_aberta' not in cols:
            return 0
        rows = conn.execute(
            'SELECT s.*, c.dia_fechamento, c.dia_vencimento FROM implantacao_cartoes_snapshot s LEFT JOIN cartoes c ON c.id = s.cartao_id AND c.usuario_id = s.usuario_id WHERE s.usuario_id = ?',
            (uid,),
        ).fetchall()
        mes_base = mes_base_implantacao(conn, uid, contexto=contexto)
        for row in rows:
            bruto = fatura_aberta_snapshot_cartao(
                row,
                mes_ref,
                data_base=(mes_base + '-01') if mes_base else None,
                dia_fechamento=(row['dia_fechamento'] if 'dia_fechamento' in row.keys() else None),
                dia_vencimento=(row['dia_vencimento'] if 'dia_vencimento' in row.keys() else None),
                contexto=contexto,
            )
            if bruto > 0:
                total += bruto
    except Exception as e:
        _log.warning('[implantacao] total_faturas_mes uid=%s mes=%s: %s', uid, mes_ref, e)
    return int(total)



def _order_expr_from_candidates(cols: set[str], order_candidates: list[tuple[str, str]] | None = None) -> str:
    exprs: list[str] = []
    for required_col, expr in (order_candidates or []):
        if not required_col or required_col in cols:
            exprs.append(expr)
    if exprs:
        return ', '.join(exprs)
    if 'id' in cols:
        return 'id DESC'
    if cols:
        return f"{sorted(cols)[0]} DESC"
    return 'rowid DESC'


def fetch_snapshot_rows(
    conn: sqlite3.Connection,
    uid: int,
    table: str,
    *,
    order_candidates: list[tuple[str, str]] | None = None,
    contexto: str = 'implantacao:list',
) -> list[dict]:
    if table not in _EXPECTED_COLUMNS:
        raise ValueError(f'Tabela de snapshot não suportada: {table}')
    cols = snapshot_cols(conn, table, contexto=contexto)
    if not cols:
        return []
    order_sql = _order_expr_from_candidates(cols, order_candidates)
    try:
        rows = conn.execute(f'SELECT * FROM {table} WHERE usuario_id = ? ORDER BY {order_sql}', (uid,)).fetchall()
        return [dict(row) for row in rows]
    except sqlite3.OperationalError:
        return []
    except Exception as e:
        _log.warning('[implantacao] fetch_snapshot_rows table=%s uid=%s: %s', table, uid, e)
        return []

def patrimonio_implantado_resumo(conn: sqlite3.Connection, uid: int, *, contexto: str = 'implantacao:patrimonio') -> Dict[str, int]:
    contas_cent = 0
    bens_cent = 0
    investimentos_cent = 0
    projetos_cent = 0
    dividas_cent = 0
    try:
        cols = snapshot_cols(conn, 'implantacao_contas_snapshot', contexto=contexto)
        saldo_expr = 'COALESCE(saldo_disponivel, saldo_inicial, 0)' if 'saldo_disponivel' in cols else 'COALESCE(saldo_inicial,0)'
        row = conn.execute(
            f'SELECT COALESCE(SUM({saldo_expr}),0) AS total FROM implantacao_contas_snapshot WHERE usuario_id=?',
            (uid,),
        ).fetchone()
        contas_cent = int((row or {'total': 0})['total'] or 0)
    except Exception as e:
        _log.warning('[implantacao] patrimonio contas uid=%s: %s', uid, e)

    try:
        cols = snapshot_cols(conn, 'implantacao_patrimonio_snapshot', contexto=contexto)
        tipo_expr = "LOWER(COALESCE(tipo,''))" if 'tipo' in cols else "''"
        valor_expr = 'COALESCE(valor_referencia,0)' if 'valor_referencia' in cols else '0'
        acum_expr = 'COALESCE(acumulado,0)' if 'acumulado' in cols else valor_expr
        rows = conn.execute(
            f'SELECT {tipo_expr} AS tipo, {valor_expr} AS valor_ref, {acum_expr} AS acumulado FROM implantacao_patrimonio_snapshot WHERE usuario_id=?',
            (uid,),
        ).fetchall()
        for row in rows:
            tipo = str(row['tipo'] or '').lower()
            if tipo == 'bem':
                bens_cent += int(row['valor_ref'] or 0)
            elif tipo == 'investimento':
                investimentos_cent += int(row['valor_ref'] or 0)
            elif tipo == 'projeto':
                projetos_cent += int(row['acumulado'] or 0)
            else:
                bens_cent += int(row['valor_ref'] or 0)
    except Exception as e:
        _log.warning('[implantacao] patrimonio ativos uid=%s: %s', uid, e)

    try:
        row = conn.execute(
            'SELECT COALESCE(SUM(COALESCE(saldo_devedor,0)),0) AS total FROM implantacao_dividas_snapshot WHERE usuario_id=?',
            (uid,),
        ).fetchone()
        dividas_cent = int((row or {'total': 0})['total'] or 0)
    except Exception as e:
        _log.warning('[implantacao] patrimonio dividas uid=%s: %s', uid, e)

    ativos_cent = contas_cent + bens_cent + investimentos_cent + projetos_cent
    return {
        'contas_cent': contas_cent,
        'bens_cent': bens_cent,
        'investimentos_cent': investimentos_cent,
        'projetos_cent': projetos_cent,
        'ativos_cent': ativos_cent,
        'dividas_cent': dividas_cent,
        'liquido_cent': ativos_cent - dividas_cent,
    }
