"""Regression tests for backup and scheduler integration."""

from __future__ import annotations

import gzip
import importlib
import os
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

import pytest
from werkzeug.security import generate_password_hash


MODULE_PREFIXES_TO_RESET = (
    "app",
    "wsgi",
    "database",
    "models",
    "settings",
    "blueprints",
    "common",
    "services",
    "implantacao_snapshots",
)


def _purge_project_modules() -> None:
    for name in list(sys.modules):
        if name in MODULE_PREFIXES_TO_RESET or name.startswith(
            tuple(f"{prefix}." for prefix in MODULE_PREFIXES_TO_RESET)
        ):
            sys.modules.pop(name, None)


@pytest.fixture()
def isolated_backup_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db_path = tmp_path / "financaspro_backup.db"
    backup_dir = tmp_path / "backups"
    monkeypatch.setenv("DB_PATH", str(db_path))
    monkeypatch.setenv("BACKUP_DIR", str(backup_dir))
    monkeypatch.setenv("RUN_SCHEDULER", "0")
    monkeypatch.setenv("SESSION_COOKIE_SAMESITE", "Lax")
    monkeypatch.delenv("PRODUCTION", raising=False)
    monkeypatch.delenv("SECRET_KEY", raising=False)
    _purge_project_modules()
    return db_path


@pytest.fixture(autouse=True)
def cleanup_after_test() -> None:
    yield
    _purge_project_modules()


def _seed_user() -> None:
    from database import get_db_connection

    with get_db_connection() as conn:
        conn.execute(
            """
            INSERT INTO usuarios (id, nome, email, senha, is_admin, ativo)
            VALUES (?, ?, ?, ?, 0, 1)
            """,
            (1, "Backup User", "backup@example.com", generate_password_hash("Senha@123")),
        )
        conn.commit()


@pytest.mark.integration
def test_backup_job_creates_restorable_gzip_snapshot(isolated_backup_env: Path, tmp_path: Path) -> None:
    importlib.import_module("app")
    _seed_user()

    scheduler_module = importlib.import_module("blueprints.backup_scheduler")
    backup_path = scheduler_module._criar_backup_local()

    assert backup_path is not None
    assert Path(backup_path).exists()
    assert backup_path.endswith(".db.gz")

    restored_db = tmp_path / "restored.db"
    with gzip.open(backup_path, "rb") as src, restored_db.open("wb") as dst:
        dst.write(src.read())

    with closing(sqlite3.connect(restored_db)) as conn:
        with conn:
            total_users = conn.execute("SELECT COUNT(*) FROM usuarios").fetchone()[0]

    assert total_users == 1


@pytest.mark.integration
def test_scheduler_registers_expected_jobs(isolated_backup_env: Path) -> None:
    app_module = importlib.import_module("app")
    scheduler_module = importlib.import_module("blueprints.backup_scheduler")

    scheduler = scheduler_module.init_scheduler(app_module.app)
    same_scheduler = scheduler_module.init_scheduler(app_module.app)
    try:
        assert same_scheduler is scheduler
        job_ids = {job.id for job in scheduler.get_jobs()}
        assert job_ids == {
            "backup_diario",
            "manutencao_banco",
            "lembretes_vencimentos",
            "resumo_semanal",
            "aporte_automatico_metas",
            "telegram_vencimentos",
            "telegram_resumo_semanal",
        }
    finally:
        if scheduler.running:
            scheduler.shutdown(wait=False)


@pytest.mark.unit
def test_backup_job_closes_sqlite_connections(isolated_backup_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    importlib.import_module("app")
    _seed_user()

    scheduler_module = importlib.import_module("blueprints.backup_scheduler")

    real_connect = sqlite3.connect
    tracked_connections: list[sqlite3.Connection] = []

    class TrackingConnection(sqlite3.Connection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.closed_via_api = False

        def close(self) -> None:
            self.closed_via_api = True
            super().close()

    def _connect(*args, **kwargs):
        kwargs["factory"] = TrackingConnection
        conn = real_connect(*args, **kwargs)
        tracked_connections.append(conn)
        return conn

    monkeypatch.setattr(scheduler_module.sqlite3, "connect", _connect)

    backup_path = scheduler_module._criar_backup_local()

    assert backup_path is not None
    assert len(tracked_connections) >= 2
    assert all(conn.closed_via_api for conn in tracked_connections)


@pytest.mark.unit
def test_database_maintenance_closes_sqlite_connection(isolated_backup_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    importlib.import_module("app")
    _seed_user()

    scheduler_module = importlib.import_module("blueprints.backup_scheduler")

    real_connect = sqlite3.connect
    tracked_connections: list[sqlite3.Connection] = []

    class TrackingConnection(sqlite3.Connection):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.closed_via_api = False

        def close(self) -> None:
            self.closed_via_api = True
            super().close()

    def _connect(*args, **kwargs):
        kwargs["factory"] = TrackingConnection
        conn = real_connect(*args, **kwargs)
        tracked_connections.append(conn)
        return conn

    monkeypatch.setattr(scheduler_module.sqlite3, "connect", _connect)

    scheduler_module.job_manutencao_banco()

    assert len(tracked_connections) == 1
    assert tracked_connections[0].closed_via_api is True
