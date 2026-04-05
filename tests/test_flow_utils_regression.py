from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest


MODULE_PREFIXES_TO_RESET = (
    'app',
    'wsgi',
    'database',
    'models',
    'settings',
    'blueprints',
    'module_alias',
    'sourceless_loader',
    'common',
    'services',
    'implantacao_snapshots',
    'financial_queries',
    'financial_coherence',
    'patrimonio_snapshots',
    'services_v21_additions',
    'flow_utils',
    'ai_services',
)


def _purge_project_modules() -> None:
    for name in list(sys.modules):
        if name in MODULE_PREFIXES_TO_RESET or name.startswith(tuple(f'{prefix}.' for prefix in MODULE_PREFIXES_TO_RESET)):
            sys.modules.pop(name, None)


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv('DB_PATH', str(tmp_path / 'financaspro_flow_utils.db'))
    monkeypatch.setenv('RUN_SCHEDULER', '0')
    monkeypatch.delenv('PRODUCTION', raising=False)
    _purge_project_modules()
    yield
    _purge_project_modules()


def test_flow_utils_imports_from_source_without_compiled_artifacts() -> None:
    flow_utils = importlib.import_module('flow_utils')

    assert flow_utils.__file__.replace('\\', '/').endswith('/blueprints/flow_utils.py')
    assert flow_utils.normalizar_meio_pagamento('pix_7') == 'conta_7'
    assert flow_utils.dia_referencia_para_recorrencia('2026-04-05', 'semanal') == (5, 6, None)
