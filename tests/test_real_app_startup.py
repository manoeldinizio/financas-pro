"""Smoke tests for the production application bootstrap.

The main pytest suite uses a lightweight Flask app fixture for most functional
checks. These tests import the real entrypoints (``app.py`` and ``wsgi.py``),
exercise the actual blueprint graph and guard against regressions in the
production bootstrap.
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pyotp
import pytest
from werkzeug.security import generate_password_hash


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
    'consorcio',
    'financiamento',
    'config_helpers',
    'config_categorias',
    'config_implantacao',
    'config',
    'lancar_texto',
    'push_notifications',
    'telegram_bot',
    'app_logger',
)


def _purge_project_modules() -> None:
    for name in list(sys.modules):
        if name in MODULE_PREFIXES_TO_RESET or name.startswith(
            tuple(f'{prefix}.' for prefix in MODULE_PREFIXES_TO_RESET)
        ):
            sys.modules.pop(name, None)


@pytest.fixture()
def isolated_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db_path = tmp_path / 'financaspro_real_app.db'
    monkeypatch.setenv('DB_PATH', str(db_path))
    monkeypatch.setenv('RUN_SCHEDULER', '0')
    monkeypatch.setenv('SESSION_COOKIE_SAMESITE', 'Lax')
    monkeypatch.delenv('PRODUCTION', raising=False)
    monkeypatch.delenv('SECRET_KEY', raising=False)
    monkeypatch.delenv('TELEGRAM_WEBHOOK_SECRET', raising=False)
    _purge_project_modules()
    return db_path


@pytest.fixture(autouse=True)
def cleanup_after_test() -> None:
    yield
    _purge_project_modules()


def _seed_user(email: str = 'teste@example.com', senha: str = 'Senha@123', *, is_admin: bool = True) -> None:
    from database import get_db_connection

    with get_db_connection() as conn:
        conn.execute(
            """
            INSERT INTO usuarios (nome, email, senha, is_admin, ativo)
            VALUES (?, ?, ?, ?, 1)
            """,
            ('Usuário Teste', email, generate_password_hash(senha), 1 if is_admin else 0),
        )
        conn.commit()


@pytest.mark.integration
def test_real_app_boots_and_registers_full_blueprint_graph(isolated_env: Path) -> None:
    app_module = importlib.import_module('app')
    app = app_module.app

    assert isolated_env.exists(), 'A importação da app real deve inicializar o banco'
    assert len(app.blueprints) == 27
    assert len(app.url_map._rules) >= 150
    assert {'auth', 'dashboard', 'config', 'relatorio', 'telegram_bot'} <= set(app.blueprints)
    assert 'brl' in app.jinja_env.filters
    assert 'dataBR' in app.jinja_env.filters
    assert 'mesBR' in app.jinja_env.filters
    assert 'icone' in app.jinja_env.filters

    with app.test_client() as client:
        health = client.get('/health')
        login = client.get('/login')
        csrf = client.get('/api/csrf-token')

    assert health.status_code == 200
    assert health.is_json
    assert health.headers['X-Content-Type-Options'] == 'nosniff'
    assert login.status_code == 200
    assert 'text/html' in login.content_type
    assert csrf.status_code == 200
    assert csrf.is_json


@pytest.mark.integration
def test_wsgi_entrypoint_exposes_real_application(isolated_env: Path) -> None:
    wsgi_module = importlib.import_module('wsgi')

    assert hasattr(wsgi_module, 'application')
    assert wsgi_module.application is importlib.import_module('app').app
    assert os.environ['DB_PATH'] == str(isolated_env)


def _seed_user_with_2fa(user_id: int = 1) -> str:
    from database import get_db_connection

    secret = pyotp.random_base32()
    with get_db_connection() as conn:
        conn.execute(
            """
            INSERT INTO usuarios (id, nome, email, senha, is_admin, ativo)
            VALUES (?, ?, ?, ?, 0, 1)
            """,
            (user_id, 'Usuário 2FA', '2fa@example.com', generate_password_hash('Senha@123')),
        )
        conn.execute(
            'INSERT INTO usuario_2fa (usuario_id, secret, ativo) VALUES (?, ?, 1)',
            (user_id, secret),
        )
        conn.commit()
    return secret


@pytest.mark.integration
def test_real_app_2fa_preserves_next_redirect(isolated_env: Path) -> None:
    app_module = importlib.import_module('app')
    app = app_module.app
    secret = _seed_user_with_2fa()

    with app.test_client() as client:
        client.get('/login?next=/relatorio/mes')
        with client.session_transaction() as sess:
            csrf_token = sess['_csrf_token']

        login_resp = client.post(
            '/login?next=/relatorio/mes',
            data={
                'email': '2fa@example.com',
                'senha': 'Senha@123',
                'csrf_token': csrf_token,
            },
            follow_redirects=False,
        )

        assert login_resp.status_code == 302
        assert login_resp.headers['Location'].endswith('/login/2fa')

        code = pyotp.TOTP(secret).now()
        second_factor_resp = client.post(
            '/login/2fa',
            data={
                'codigo': code,
                'csrf_token': csrf_token,
            },
            follow_redirects=False,
        )

        assert second_factor_resp.status_code == 302
        assert second_factor_resp.headers['Location'].endswith('/relatorio/mes')

        with client.session_transaction() as sess:
            assert '2fa_uid' not in sess
            assert '2fa_next' not in sess
            assert '2fa_remember' not in sess


@pytest.mark.integration
def test_real_app_2fa_preserves_remember_cookie(isolated_env: Path) -> None:
    app_module = importlib.import_module('app')
    app = app_module.app
    secret = _seed_user_with_2fa()

    with app.test_client() as client:
        client.get('/login')
        with client.session_transaction() as sess:
            csrf_token = sess['_csrf_token']

        login_resp = client.post(
            '/login',
            data={
                'email': '2fa@example.com',
                'senha': 'Senha@123',
                'lembrar': '1',
                'csrf_token': csrf_token,
            },
            follow_redirects=False,
        )

        assert login_resp.status_code == 302
        assert login_resp.headers['Location'].endswith('/login/2fa')

        code = pyotp.TOTP(secret).now()
        second_factor_resp = client.post(
            '/login/2fa',
            data={
                'codigo': code,
                'csrf_token': csrf_token,
            },
            follow_redirects=False,
        )

        remember_cookies = [
            header
            for header in second_factor_resp.headers.getlist('Set-Cookie')
            if header.startswith('remember_token=')
        ]

        assert remember_cookies, 'O login com 2FA deve preservar o remember_token do usuário.'


@pytest.mark.integration
def test_real_app_renders_authenticated_core_pages(isolated_env: Path) -> None:
    app_module = importlib.import_module('app')
    app = app_module.app
    _seed_user()

    with app.test_client() as client:
        client.get('/login')
        with client.session_transaction() as sess:
            csrf_token = sess['_csrf_token']

        login_resp = client.post(
            '/login',
            data={
                'email': 'teste@example.com',
                'senha': 'Senha@123',
                'csrf_token': csrf_token,
            },
            follow_redirects=False,
        )
        assert login_resp.status_code == 302
        assert login_resp.headers['Location'].endswith('/dashboard')

        for path in ('/', '/dashboard', '/config', '/relatorio/mes', '/conta-cartao', '/telegram/config'):
            response = client.get(path, follow_redirects=False)
            assert response.status_code == 200, f'{path} deve renderizar na app real'
            assert 'text/html' in response.content_type
            assert response.headers['X-Frame-Options'] == 'SAMEORIGIN'


@pytest.mark.integration
def test_real_app_telegram_webhook_bypasses_csrf_but_keeps_auth_guard(isolated_env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('TELEGRAM_WEBHOOK_SECRET', 'segredo-real')
    _purge_project_modules()
    app_module = importlib.import_module('app')
    app = app_module.app

    with app.test_client() as client:
        response = client.post(
            '/telegram/webhook',
            json={},
            headers={'X-Telegram-Bot-Api-Secret-Token': 'segredo-invalido'},
        )

    assert response.status_code == 403
    assert response.is_json
    assert response.get_json() == {'ok': False}
