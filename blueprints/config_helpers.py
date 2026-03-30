"""
FinançasPro - Shared Configuration Helpers

This module contains utility functions shared across multiple configuration modules.
"""
from __future__ import annotations

import logging
_log = logging.getLogger(__name__)

from datetime import datetime, date, timedelta
from database import get_db_connection
from implantacao_snapshots import snapshot_cols


def _safe_int(value, default: int, *, min_value: int | None = None, max_value: int | None = None) -> int:
    try:
        result = int(str(value).strip())
    except (TypeError, ValueError):
        result = int(default)
    if min_value is not None:
        result = max(min_value, result)
    if max_value is not None:
        result = min(max_value, result)
    return result


def _table_cols(conn, table: str) -> set[str]:
    return snapshot_cols(conn, table, contexto='config')


def _compute_db_perf(conn) -> dict:
    perf = {"page_count": 0, "freelist_count": 0, "fragment_pct": 0, "wal_size_mb": 0.0}
    try:
        page_count = int((conn.execute("PRAGMA page_count").fetchone() or [0])[0] or 0)
        freelist = int((conn.execute("PRAGMA freelist_count").fetchone() or [0])[0] or 0)
        perf["page_count"] = page_count
        perf["freelist_count"] = freelist
        perf["fragment_pct"] = round((freelist / page_count) * 100, 1) if page_count > 0 else 0.0
    except Exception as e:
        _log.warning("[config] db_perf pragmas: %s", e)
    try:
        wal_mode = str((conn.execute("PRAGMA journal_mode").fetchone() or [""])[0] or "").lower()
        if wal_mode == 'wal':
            db_info = conn.execute("PRAGMA database_list").fetchone()
            db_path = db_info[2] if db_info and len(db_info) >= 3 else ""
            if db_path:
                from pathlib import Path as _Path
                wal_file = _Path(str(db_path) + '-wal')
                perf['wal_size_mb'] = round((wal_file.stat().st_size / (1024 * 1024)), 2) if wal_file.exists() else 0.0
    except Exception as e:
        _log.warning("[config] db_perf wal: %s", e)
    return perf

