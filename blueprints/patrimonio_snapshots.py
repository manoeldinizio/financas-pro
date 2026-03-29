from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, Iterable, List, Optional

from database import registrar_fallback_schema
from implantacao_snapshots import table_cols
from services import _centavos_to_reais
import requests

_log = logging.getLogger(__name__)

_LEGACY_COLS = {'total_bens', 'total_investimentos', 'total_reserva', 'total_dividas', 'saldo_contas'}


def patrimonio_snapshot_cols(conn: sqlite3.Connection, *, contexto: str = 'patrimonio') -> set[str]:
    return table_cols(conn, 'patrimonio_snapshots', contexto=contexto)


def patrimonio_totais_atuais(conn: sqlite3.Connection, uid: int) -> Dict[str, int]:
    contas_cent = 0
    try:
        contas = conn.execute('SELECT saldo_atual FROM contas WHERE usuario_id = ?', (uid,)).fetchall()
        contas_cent = sum(int((row['saldo_atual'] if row and 'saldo_atual' in row.keys() else 0) or 0) for row in contas)
    except Exception as e:
        _log.warning('[patrimonio_snapshots] contas uid=%s: %s', uid, e)

    bens_cent = 0
    investimentos_cent = 0
    dividas_cent = 0
    reserva_cent = 0
    total_fixa_cent = 0
    total_variavel_cent = 0

    try:
        rows = conn.execute(
            'SELECT tipo, classe_investimento, valor, acumulado, saldo_devedor FROM patrimonio WHERE usuario_id = ?',
            (uid,),
        ).fetchall()
        for row in rows:
            tipo = str((row['tipo'] if 'tipo' in row.keys() else '') or '').strip().lower()
            classe = str((row['classe_investimento'] if 'classe_investimento' in row.keys() else '') or '').strip().lower()
            valor_cent = int((row['valor'] if 'valor' in row.keys() else 0) or 0)
            acumulado_cent = int((row['acumulado'] if 'acumulado' in row.keys() else 0) or 0)
            saldo_devedor_cent = int((row['saldo_devedor'] if 'saldo_devedor' in row.keys() else 0) or 0)
            if tipo == 'bem':
                bens_cent += valor_cent
            elif tipo == 'investimento':
                investimentos_cent += valor_cent
                if classe == 'fixa':
                    total_fixa_cent += valor_cent
                elif classe in {'variável', 'variavel'}:
                    total_variavel_cent += valor_cent
            elif tipo == 'divida':
                dividas_cent += saldo_devedor_cent
            elif tipo in {'projeto', 'reserva'}:
                reserva_cent += acumulado_cent
    except Exception as e:
        _log.warning('[patrimonio_snapshots] patrimonio uid=%s: %s', uid, e)

    ativos_cent = contas_cent + bens_cent + investimentos_cent + reserva_cent
    passivos_cent = dividas_cent
    liquido_cent = ativos_cent - passivos_cent
    base_invest = total_fixa_cent + total_variavel_cent
    pct_variavel = round((total_variavel_cent / base_invest) * 100.0, 1) if base_invest > 0 else 0.0
    return {
        'contas_cent': contas_cent,
        'bens_cent': bens_cent,
        'investimentos_cent': investimentos_cent,
        'reserva_cent': reserva_cent,
        'dividas_cent': dividas_cent,
        'total_fixa_cent': total_fixa_cent,
        'total_variavel_cent': total_variavel_cent,
        'ativos_cent': ativos_cent,
        'passivos_cent': passivos_cent,
        'liquido_cent': liquido_cent,
        'pct_variavel': pct_variavel,
    }


def _build_snapshot_upsert_sql(cols: Iterable[str]) -> str:
    cols_list = list(cols)
    placeholders = ', '.join(['?'] * len(cols_list))
    updates = ', '.join([f'{col}=excluded.{col}' for col in cols_list if col not in {'usuario_id', 'ano_mes'}])
    return (
        f"INSERT INTO patrimonio_snapshots ({', '.join(cols_list)}) VALUES ({placeholders}) "
        f'ON CONFLICT(usuario_id, ano_mes) DO UPDATE SET {updates}'
    )


def build_patrimonio_snapshot_payload(
    conn: sqlite3.Connection,
    uid: int,
    ano_mes: str,
    *,
    contexto: str = 'patrimonio',
) -> Dict[str, Any]:
    totals = patrimonio_totais_atuais(conn, uid)
    snap_cols = patrimonio_snapshot_cols(conn, contexto=contexto)
    if {'total_ativos', 'total_passivos', 'pct_variavel'} - snap_cols:
        registrar_fallback_schema(
            f'{contexto}:legacy-save',
            'Fallback de schema antigo em patrimonio_snapshots: salvando snapshot com compatibilidade entre colunas antigas e novas.',
        )
    payload: Dict[str, Any] = {
        'usuario_id': uid,
        'ano_mes': ano_mes,
        'patrimonio_liquido': int(totals['liquido_cent'] or 0),
        'total_fixa': int(totals['total_fixa_cent'] or 0),
        'total_variavel': int(totals['total_variavel_cent'] or 0),
    }
    if 'total_ativos' in snap_cols:
        payload['total_ativos'] = int(totals['ativos_cent'] or 0)
    if 'total_passivos' in snap_cols:
        payload['total_passivos'] = int(totals['passivos_cent'] or 0)
    if 'pct_variavel' in snap_cols:
        payload['pct_variavel'] = float(totals['pct_variavel'] or 0.0)
    legacy_payload = {
        'total_bens': int(totals['bens_cent'] or 0),
        'total_investimentos': int(totals['investimentos_cent'] or 0),
        'total_reserva': int(totals['reserva_cent'] or 0),
        'total_dividas': int(totals['dividas_cent'] or 0),
        'saldo_contas': int(totals['contas_cent'] or 0),
    }
    for col, value in legacy_payload.items():
        if col in snap_cols:
            payload[col] = value
    return payload


def save_patrimonio_snapshot(
    conn: sqlite3.Connection,
    uid: int,
    ano_mes: str,
    *,
    contexto: str = 'patrimonio',
) -> Dict[str, Any]:
    payload = build_patrimonio_snapshot_payload(conn, uid, ano_mes, contexto=contexto)
    ordered_cols = list(payload.keys())
    conn.execute(_build_snapshot_upsert_sql(ordered_cols), tuple(payload[col] for col in ordered_cols))
    return payload


def _normalize_snapshot_row(row: dict | sqlite3.Row, cols: set[str], *, contexto: str) -> Dict[str, Any]:
    if _LEGACY_COLS.intersection(cols):
        registrar_fallback_schema(
            f'{contexto}:legacy-load',
            'Fallback de schema antigo em patrimonio_snapshots: leitura compatível com colunas antigas e novas.',
        )
    data = dict(row)
    total_fixa_cent = int(data.get('total_fixa') or 0)
    total_variavel_cent = int(data.get('total_variavel') or 0)
    patrimonio_liquido_cent = int(data.get('patrimonio_liquido') or 0)
    if not patrimonio_liquido_cent and _LEGACY_COLS.intersection(cols):
        patrimonio_liquido_cent = (
            int(data.get('saldo_contas') or 0)
            + int(data.get('total_bens') or 0)
            + int(data.get('total_investimentos') or 0)
            + int(data.get('total_reserva') or 0)
            - int(data.get('total_dividas') or 0)
        )
    total_ativos_cent = int(data.get('total_ativos') or 0)
    if not total_ativos_cent and _LEGACY_COLS.intersection(cols):
        total_ativos_cent = (
            int(data.get('saldo_contas') or 0)
            + int(data.get('total_bens') or 0)
            + int(data.get('total_investimentos') or 0)
            + int(data.get('total_reserva') or 0)
        )
    total_passivos_cent = int(data.get('total_passivos') or 0)
    if not total_passivos_cent and _LEGACY_COLS.intersection(cols):
        total_passivos_cent = int(data.get('total_dividas') or 0)
    if not patrimonio_liquido_cent and (total_ativos_cent or total_passivos_cent):
        patrimonio_liquido_cent = total_ativos_cent - total_passivos_cent
    pct_variavel = data.get('pct_variavel')
    if pct_variavel in (None, ''):
        base = total_fixa_cent + total_variavel_cent
        pct_variavel = round((total_variavel_cent / base) * 100.0, 1) if base > 0 else 0.0
    else:
        try:
            pct_variavel = round(float(pct_variavel), 1)
        except (requests.exceptions.RequestException, ConnectionError, TimeoutError):
            pct_variavel = 0.0

    data['patrimonio_liquido_cent'] = patrimonio_liquido_cent
    data['total_fixa_cent'] = total_fixa_cent
    data['total_variavel_cent'] = total_variavel_cent
    investido_cent = total_fixa_cent + total_variavel_cent
    if not investido_cent and 'total_investimentos' in data:
        investido_cent = int(data.get('total_investimentos') or 0)
    data['investido_cent'] = investido_cent
    data['total_ativos_cent'] = total_ativos_cent
    data['total_passivos_cent'] = total_passivos_cent
    data['patrimonio_liquido'] = _centavos_to_reais(patrimonio_liquido_cent, 0.0)
    data['total_fixa'] = _centavos_to_reais(total_fixa_cent, 0.0)
    data['total_variavel'] = _centavos_to_reais(total_variavel_cent, 0.0)
    data['pct_variavel'] = pct_variavel
    return data


def list_patrimonio_snapshots(
    conn: sqlite3.Connection,
    uid: int,
    *,
    limit: int = 12,
    order: str = 'DESC',
    contexto: str = 'patrimonio',
) -> List[Dict[str, Any]]:
    cols = patrimonio_snapshot_cols(conn, contexto=contexto)
    sentido = 'ASC' if str(order).upper() == 'ASC' else 'DESC'
    params: List[Any] = [uid]
    if int(limit or 0) > 0 and sentido == 'ASC':
        sql = (
            'SELECT * FROM ('
            'SELECT * FROM patrimonio_snapshots WHERE usuario_id = ? ORDER BY ano_mes DESC LIMIT ?'
            ') t ORDER BY ano_mes ASC'
        )
        params.append(int(limit))
    else:
        sql = f'SELECT * FROM patrimonio_snapshots WHERE usuario_id = ? ORDER BY ano_mes {sentido}'
        if int(limit or 0) > 0:
            sql += ' LIMIT ?'
            params.append(int(limit))
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
    except Exception as e:
        _log.warning('[patrimonio_snapshots] list uid=%s: %s', uid, e)
        return []
    return [_normalize_snapshot_row(row, cols, contexto=contexto) for row in rows]


def patrimonio_snapshot_por_mes(
    conn: sqlite3.Connection,
    uid: int,
    ano_mes: str,
    *,
    contexto: str = 'patrimonio',
) -> Optional[Dict[str, Any]]:
    cols = patrimonio_snapshot_cols(conn, contexto=contexto)
    try:
        row = conn.execute(
            'SELECT * FROM patrimonio_snapshots WHERE usuario_id = ? AND ano_mes = ? ORDER BY id DESC LIMIT 1',
            (uid, ano_mes),
        ).fetchone()
    except Exception as e:
        _log.warning('[patrimonio_snapshots] por_mes uid=%s ano_mes=%s: %s', uid, ano_mes, e)
        return None
    return _normalize_snapshot_row(row, cols, contexto=contexto) if row else None


def latest_patrimonio_snapshot(
    conn: sqlite3.Connection,
    uid: int,
    *,
    contexto: str = 'patrimonio',
) -> Optional[Dict[str, Any]]:
    rows = list_patrimonio_snapshots(conn, uid, limit=1, order='DESC', contexto=contexto)
    return rows[0] if rows else None


def investido_total_cent(conn: sqlite3.Connection, uid: int, *, contexto: str = 'patrimonio') -> int:
    snap = latest_patrimonio_snapshot(conn, uid, contexto=contexto)
    if snap and int(snap.get('investido_cent') or 0) > 0:
        return int(snap.get('investido_cent') or 0)
    try:
        row = conn.execute(
            "SELECT COALESCE(SUM(valor),0) AS total FROM patrimonio WHERE usuario_id = ? "
            "AND lower(COALESCE(classe_investimento,'')) IN ('fixa','variável','variavel')",
            (uid,),
        ).fetchone()
        return int((row or {'total': 0})['total'] or 0)
    except Exception as e:
        _log.warning('[patrimonio_snapshots] investido_total uid=%s: %s', uid, e)
        return 0
