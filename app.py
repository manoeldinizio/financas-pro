from __future__ import annotations

import calendar
import os
import secrets
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any

from flask import Flask, abort, request, session
from flask_login import LoginManager, current_user

from app_logger import init_logging
from blueprints.auth import _init_limiter
from database import get_db_connection, iniciar_banco_automatico
from models import User
from settings import APP_VERSION, SECRET_KEY


BLUEPRINT_MODULES = (
    'blueprints.auth',
    'blueprints.admin',
    'blueprints.assistente',
    'blueprints.casa',
    'blueprints.config',
    'blueprints.config_categorias',
    'blueprints.config_implantacao',
    'blueprints.consorcio',
    'blueprints.contas',
    'blueprints.cotacoes',
    'blueprints.dashboard',
    'blueprints.envelopes',
    'blueprints.financiamento',
    'blueprints.importacao',
    'blueprints.lancamentos',
    'blueprints.lancar_texto',
    'blueprints.metas',
    'blueprints.moedas',
    'blueprints.notificacoes',
    'blueprints.ocr_recibo',
    'blueprints.orcamento',
    'blueprints.patrimonio',
    'blueprints.push_notifications',
    'blueprints.relatorio',
    'blueprints.relatorio_anual',
    'blueprints.split',
    'blueprints.telegram_bot',
)

CSRF_EXEMPT_ENDPOINTS = {
    'static',
    'telegram_bot.webhook',
}


iniciar_banco_automatico()


def _load_blueprint_modules():
    import importlib

    modules = []
    for module_name in BLUEPRINT_MODULES:
        modules.append(importlib.import_module(module_name))
    return modules


def _format_brl(value: Any) -> str:
    if value in (None, ''):
        amount = 0.0
    elif isinstance(value, bool):
        amount = float(int(value))
    elif isinstance(value, int):
        amount = value / 100.0
    elif isinstance(value, float):
        amount = value
    else:
        text = str(value).strip()
        if not text:
            amount = 0.0
        else:
            cleaned = text.replace('R$', '').replace(' ', '')
            if ',' in cleaned and '.' in cleaned:
                if cleaned.rfind(',') > cleaned.rfind('.'):
                    cleaned = cleaned.replace('.', '').replace(',', '.')
                else:
                    cleaned = cleaned.replace(',', '')
            elif ',' in cleaned:
                cleaned = cleaned.replace('.', '').replace(',', '.')
            try:
                amount = float(cleaned)
            except ValueError:
                amount = 0.0
    return f'R$ {amount:,.2f}'.replace(',', 'X').replace('.', ',').replace('X', '.')



UI_TEXT = SimpleNamespace(
    dashboard='Dashboard',
    lancar_texto='Lançar por texto',
    orcamento='Orçamento',
    notificacoes='Notificações',
    seguranca='Segurança',
    config_contas='Configuração de contas',
)

MONTHS_PT_BR = {
    1: 'janeiro', 2: 'fevereiro', 3: 'março', 4: 'abril', 5: 'maio', 6: 'junho',
    7: 'julho', 8: 'agosto', 9: 'setembro', 10: 'outubro', 11: 'novembro', 12: 'dezembro',
}


def _coerce_date(value: Any) -> date | None:
    if value in (None, ''):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text:
        return None
    for parser in (date.fromisoformat, lambda raw: datetime.fromisoformat(raw).date()):
        try:
            return parser(text)
        except ValueError:
            continue
    for fmt in ('%d/%m/%Y', '%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S'):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _format_data_br(value: Any) -> str:
    dt = _coerce_date(value)
    return dt.strftime('%d/%m/%Y') if dt else (str(value) if value not in (None, '') else '—')


def _format_mes_br(value: Any) -> str:
    if value in (None, ''):
        return '—'
    if isinstance(value, (date, datetime)):
        dt = _coerce_date(value)
        return f"{MONTHS_PT_BR.get(dt.month, calendar.month_name[dt.month].lower())}/{dt.year}" if dt else '—'
    text = str(value).strip()
    if len(text) >= 7 and text[4] == '-':
        try:
            year = int(text[:4])
            month = int(text[5:7])
            return f"{MONTHS_PT_BR.get(month, str(month))}/{year}"
        except ValueError:
            pass
    dt = _coerce_date(text)
    if dt:
        return f"{MONTHS_PT_BR.get(dt.month, calendar.month_name[dt.month].lower())}/{dt.year}"
    return text




def _nav_item(*, key: str, label: str, href: str, icon: str, tone: str = 'neutral', active: bool = False, badge: str | None = None, track_recent: bool = True) -> dict[str, Any]:
    palette = {
        'brand': ('var(--brand-lt)', 'var(--brand)'),
        'success': ('var(--receita-bg)', 'var(--receita)'),
        'warning': ('var(--pendente-bg)', 'var(--pendente)'),
        'danger': ('var(--despesa-bg)', 'var(--despesa)'),
        'purple': ('rgba(99,102,241,.12)', 'var(--purple)'),
        'info': ('rgba(59,130,246,.12)', '#2563EB'),
        'admin': ('rgba(17,24,39,.08)', '#111827'),
        'neutral': ('var(--surface-3)', 'var(--text-2)'),
    }
    icon_bg, icon_color = palette.get(tone, palette['neutral'])
    return {
        'key': key,
        'label': label,
        'href': href,
        'icon': icon,
        'tone': tone,
        'active': active,
        'badge': badge,
        'track_recent': track_recent,
        'icon_bg': icon_bg,
        'icon_color': icon_color,
    }


def _build_navigation_context() -> dict[str, Any]:
    endpoint = request.endpoint or ''
    primary = [
        _nav_item(key='dashboard', label='Início', href='/', icon='bi-grid-1x2', tone='brand', active=endpoint == 'dashboard.dashboard'),
        _nav_item(key='lancamentos', label='Lançamentos', href='/lancamentos', icon='bi-journal-text', tone='success', active='lancamentos' in endpoint and endpoint != 'lancamentos.lancar'),
        _nav_item(key='contas', label='Contas', href='/conta-cartao', icon='bi-credit-card-2-front', tone='info', active=endpoint.startswith('contas.')),
        _nav_item(key='orcamento', label='Orçamento', href='/orcamento', icon='bi-bullseye', tone='warning', active='orcamento' in endpoint),
    ]
    mobile_highlights = [
        _nav_item(key='dashboard', label='Início', href='/', icon='bi-grid-1x2', tone='brand', active=endpoint == 'dashboard.dashboard'),
        _nav_item(key='lancar_texto', label='Lançar por texto', href='/lancar-texto', icon='bi-chat-dots-fill', tone='purple', active=endpoint == 'lancar_texto.lancar_texto'),
        _nav_item(key='orcamento', label='Orçamento', href='/orcamento', icon='bi-bullseye', tone='warning', active='orcamento' in endpoint),
    ]
    groups = [
        {
            'title': 'Planejamento',
            'admin_only': False,
            'items': [
                _nav_item(key='relatorio', label='Relatórios', href='/relatorio/mes', icon='bi-graph-up-arrow', tone='info', active=endpoint.startswith('relatorio.') or endpoint.startswith('relatorio_anual.')),
                _nav_item(key='metas', label='Metas', href='/metas', icon='bi-flag-fill', tone='success', active=endpoint.startswith('metas.')),
                _nav_item(key='patrimonio', label='Patrimônio', href='/patrimonio', icon='bi-piggy-bank-fill', tone='brand', active=endpoint.startswith('patrimonio.')),
                _nav_item(key='notificacoes', label='Notificações', href='/notificacoes', icon='bi-bell-fill', tone='warning', active=endpoint.startswith('notificacoes.')),
            ],
        },
        {
            'title': 'Automação',
            'admin_only': False,
            'items': [
                _nav_item(key='lancar_texto', label='Lançar por texto', href='/lancar-texto', icon='bi-chat-dots-fill', tone='purple', active=endpoint == 'lancar_texto.lancar_texto'),
                _nav_item(key='ocr', label='Lançar por foto', href='/ocr-recibo', icon='bi-receipt', tone='danger', active=endpoint.startswith('ocr_recibo.')),
                _nav_item(key='importacao', label='Importar extrato', href='/importar', icon='bi-cloud-upload', tone='info', active=endpoint.startswith('importacao.')),
                _nav_item(key='telegram', label='Telegram', href='/telegram/config', icon='bi-telegram', tone='brand', active=endpoint.startswith('telegram_bot.')),
                _nav_item(key='rateio', label='Rateio', href='/acertos', icon='bi-people-fill', tone='success', active=endpoint.startswith('split.')),
            ],
        },
    ]
    if getattr(current_user, 'is_authenticated', False):
        admin_items = [
            _nav_item(key='config', label='Configurações', href='/config', icon='bi-gear-fill', tone='neutral', active=endpoint.startswith('config.')),
            _nav_item(key='categorias', label='Categorias', href='/config/categorias', icon='bi-tags-fill', tone='neutral', active=endpoint.startswith('config_categorias.')),
            _nav_item(key='implantacao', label='Implantação', href='/config/implantacao', icon='bi-database-fill-gear', tone='neutral', active=endpoint.startswith('config_implantacao.')),
        ]
        if getattr(current_user, 'is_admin', False):
            admin_items.append(_nav_item(key='admin', label='Administração', href='/admin/', icon='bi-shield-lock-fill', tone='admin', active=endpoint.startswith('admin.'), badge='Admin'))
        groups.append({'title': 'Configuração', 'admin_only': bool(getattr(current_user, 'is_admin', False)), 'items': admin_items})

    nav_recent_catalog = {item['key']: item for item in [*primary, *mobile_highlights, *[i for g in groups for i in g['items']]]}
    return {
        'nav_primary_items': primary,
        'nav_mobile_highlights': mobile_highlights,
        'nav_more_groups': groups,
        'nav_more_active': any(item['active'] for group in groups for item in group['items']),
        'nav_recent_catalog': nav_recent_catalog,
    }

def _format_pct(value: Any, decimals: int = 1) -> str:
    try:
        casas = max(0, int(decimals))
    except (TypeError, ValueError):
        casas = 1
    try:
        return f'{float(value):.{casas}f}%'.replace('.', ',')
    except (TypeError, ValueError):
        return ('0' if casas == 0 else f'0,{"0" * casas}') + '%'


app = Flask(__name__)
app.config.update(
    SECRET_KEY=SECRET_KEY,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE=os.getenv('SESSION_COOKIE_SAMESITE', 'Lax'),
    SESSION_COOKIE_SECURE=os.getenv('PRODUCTION', '').strip().lower() in {'1', 'true', 'yes', 'on'},
    REMEMBER_COOKIE_HTTPONLY=True,
    REMEMBER_COOKIE_SAMESITE=os.getenv('SESSION_COOKIE_SAMESITE', 'Lax'),
    TESTING=False,
)

init_logging(app)

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'auth.login'
login_manager.login_message_category = 'warning'


@login_manager.user_loader
def load_user(user_id: str) -> User | None:
    try:
        uid = int(user_id)
    except (TypeError, ValueError):
        return None

    with get_db_connection() as conn:
        row = conn.execute(
            'SELECT id, nome, email, is_admin, ativo, casa_id FROM usuarios WHERE id = ?',
            (uid,),
        ).fetchone()

    if not row:
        return None

    return User(
        id=int(row['id']),
        nome=row['nome'],
        email=row['email'],
        is_admin=bool(int(row['is_admin'] or 0)),
        ativo=bool(int(1 if row['ativo'] is None else row['ativo'])),
        casa_id=row['casa_id'] if 'casa_id' in row.keys() else None,
    )


def _ensure_csrf_token() -> str:
    token = session.get('_csrf_token')
    if not token:
        token = secrets.token_urlsafe(32)
        session['_csrf_token'] = token
    return token


@app.template_filter('brl')
def jinja_brl(value: Any) -> str:
    return _format_brl(value)


@app.template_filter('dataBR')
def jinja_data_br(value: Any) -> str:
    return _format_data_br(value)


@app.template_filter('mesBR')
def jinja_mes_br(value: Any) -> str:
    return _format_mes_br(value)


@app.template_filter('pct')
def jinja_pct(value: Any, decimals: int = 1) -> str:
    return _format_pct(value, decimals)


@app.template_filter('icone')
def jinja_icone_categoria(value: Any) -> str:
    from common import icone_categoria

    try:
        return icone_categoria(str(value or ''))
    except Exception:
        return '📁'


@app.context_processor
def inject_global_template_context() -> dict[str, object]:
    return {
        'csrf_token': _ensure_csrf_token(),
        'app_version': APP_VERSION,
        'current_user': current_user,
        'ui_text': UI_TEXT,
        **_build_navigation_context(),
    }


@app.before_request
def csrf_protect() -> None:
    if request.method in {'GET', 'HEAD', 'OPTIONS', 'TRACE'}:
        _ensure_csrf_token()
        return

    if request.endpoint in CSRF_EXEMPT_ENDPOINTS:
        return

    session_token = session.get('_csrf_token')
    request_token = (
        request.form.get('csrf_token')
        or request.headers.get('X-CSRFToken')
        or request.headers.get('X-CSRF-Token')
    )
    if not session_token or not request_token or session_token != request_token:
        abort(400)


@app.after_request
def apply_security_headers(response):
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('Cache-Control', 'no-store')
    return response


@app.get('/health')
def health() -> tuple[dict[str, object], int]:
    return {'status': 'ok', 'app_version': APP_VERSION}, 200


@app.get('/api/csrf-token')
def api_csrf_token() -> tuple[dict[str, str], int]:
    return {'csrf_token': _ensure_csrf_token()}, 200


for _module in _load_blueprint_modules():
    app.register_blueprint(_module.bp)

_init_limiter(app)


if os.getenv('RUN_SCHEDULER', '0').strip().lower() in {'1', 'true', 'yes', 'on'}:
    try:
        from blueprints.backup_scheduler import init_scheduler

        init_scheduler(app)
    except Exception:
        app.logger.exception('Falha ao iniciar scheduler')
