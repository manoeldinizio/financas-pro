from __future__ import annotations


import logging
_log = logging.getLogger(__name__)
import os
import sys
import secrets

# Adiciona blueprints/ ao sys.path para imports funcionarem corretamente
_blueprints_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "blueprints")
if _blueprints_dir not in sys.path:
    sys.path.insert(0, _blueprints_dir)

from flask import Flask, abort, request, session, send_from_directory, Response, url_for
from flask_login import LoginManager

from database import get_db_connection, iniciar_banco_automatico, _ensure_telegram_schema
from models import User
from settings import APP_SECRET
from settings import APP_VERSION as _APP_VERSION

# Sistema de logging centralizado
from blueprints.app_logger import init_logging

# Blueprints
from blueprints.auth import bp as auth_bp, _init_limiter, _rate_limit
from blueprints.casa import bp as casa_bp
from blueprints.dashboard import bp as dashboard_bp
from blueprints.lancamentos import bp as lancamentos_bp
from blueprints.orcamento import bp as orcamento_bp
from blueprints.contas import bp as contas_bp
from blueprints.importacao import bp as importacao_bp
from blueprints.patrimonio import bp as patrimonio_bp
from blueprints.config import bp as config_bp
from blueprints.relatorio import bp as relatorio_bp
from blueprints.metas import bp as metas_bp
from blueprints.assistente import bp as assistente_bp
from blueprints.push_notifications import bp as push_bp
from blueprints.cotacoes import bp as cotacoes_bp
from blueprints.notificacoes import bp as notificacoes_bp
from blueprints.relatorio_anual import bp as relatorio_anual_bp
from blueprints.moedas import bp as moedas_bp
from blueprints.ocr_recibo import bp as ocr_recibo_bp
from blueprints.financiamento import bp as financiamento_bp
from blueprints.consorcio import bp as consorcio_bp
from blueprints.split import bp as split_bp
from blueprints.envelopes import bp as envelopes_bp
from blueprints.lancar_texto import bp as lancar_texto_bp
from blueprints.admin import bp as admin_bp
from blueprints.telegram_bot import bp as telegram_bp

app = Flask(__name__)
app.secret_key = APP_SECRET

init_logging(app)
logging.captureWarnings(True)

try:
    from flask_caching import Cache
    from settings import CACHE_TYPE, CACHE_DEFAULT_TIMEOUT, CACHE_REDIS_URL
    _cache_config = {"CACHE_TYPE": CACHE_TYPE, "CACHE_DEFAULT_TIMEOUT": CACHE_DEFAULT_TIMEOUT}
    if CACHE_TYPE in ("RedisCache", "redis"): 
        _cache_config["CACHE_REDIS_URL"] = CACHE_REDIS_URL
        
    cache = Cache(config=_cache_config)
    cache.init_app(app)
    app.extensions["fp_cache"] = cache
except ImportError:
    _log.warning('[app] Erro silencioso em: app.extensions[fp_cache] = cache')
    cache = None


def _fmt_brl(value):
    try:
        if value is None: 
            return "R$ 0,00"
        v = float(value)
    except Exception: 
        _log.warning('[app] Erro silencioso em: v = float(value)')
        return "R$ 0,00"
        
    s = f"{abs(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{'-' if v < 0 else ''}R$ {s}"


def _fmt_num(value, dec=2):
    try:
        if value is None: 
            return "0"
        v = float(value)
    except Exception: 
        _log.warning('[app] Erro silencioso em: v = float(value)')
        return "0"
    return f"{v:,.{int(dec)}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_pct(value, dec=1):
    try:
        if value is None: 
            return "—"
        v = float(value)
    except Exception: 
        _log.warning('[app] Erro silencioso em: v = float(value)')
        return "—"
    return _fmt_num(v, dec) + "%"

app.jinja_env.filters["brl"] = _fmt_brl
app.jinja_env.filters["num"] = _fmt_num
app.jinja_env.filters["pct"] = _fmt_pct
app.jinja_env.filters["abs"] = lambda v: abs(float(v or 0))

def _fmt_data_br(value):
    """Converte YYYY-MM-DD → DD/MM/AAAA. Aceita None e strings parciais."""
    if not value:
        return "—"
    s = str(value).strip()[:10]
    try:
        from datetime import datetime as _dt
        return _dt.strptime(s, "%Y-%m-%d").strftime("%d/%m/%Y")
    except Exception:
        return s

def _fmt_mes_br(value):
    """Converte YYYY-MM → Mês/AAAA (ex: 2026-03 → Março/2026)."""
    _MESES = ["Janeiro","Fevereiro","Março","Abril","Maio","Junho",
              "Julho","Agosto","Setembro","Outubro","Novembro","Dezembro"]
    if not value:
        return "—"
    try:
        parts = str(value).strip()[:7].split("-")
        return f"{_MESES[int(parts[1])-1]}/{parts[0]}"
    except Exception:
        return str(value)

app.jinja_env.filters["dataBR"] = _fmt_data_br
app.jinja_env.filters["mesBR"]  = _fmt_mes_br

from blueprints.common import icone_categoria as _icone_cat
app.jinja_env.filters["icone"] = _icone_cat

try: 
    max_mb = int(os.environ.get("MAX_UPLOAD_MB", "8"))
except Exception: 
    _log.warning('[app] Erro silencioso em: max_mb = int(os.environ.get(MAX_UPLOAD_MB, 8))')
    max_mb = 8

app.config.update(
    MAX_CONTENT_LENGTH=max_mb * 1024 * 1024,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE=os.environ.get("SESSION_COOKIE_SAMESITE", "Lax"),
)

from settings import _is_production as _is_prod
if os.environ.get("SESSION_COOKIE_SECURE", "0") == "1" or _is_prod():
    app.config["SESSION_COOKIE_SECURE"] = True

_init_limiter(app)

@app.after_request
def _security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    resp.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    resp.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; "
        "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com https://cdnjs.cloudflare.com; "
        "font-src 'self' https://fonts.gstatic.com https://cdnjs.cloudflare.com https://cdn.jsdelivr.net data:; "
        "img-src 'self' data: blob: https:; "
        "connect-src 'self' https://cdn.jsdelivr.net https://fonts.googleapis.com https://fonts.gstatic.com wss:; "
        "frame-ancestors 'none';"
    )
    if _is_prod():
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains; preload")
        resp.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
    return resp

login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "auth.login"

@login_manager.user_loader
def load_user(user_id: str):
    with get_db_connection() as conn:
        row = conn.execute(
            "SELECT id, nome, email, is_admin, ativo, casa_id FROM usuarios WHERE id = ?",
            (user_id,)
        ).fetchone()
    if row:
        return User(
            row["id"], row["nome"], row["email"],
            is_admin=bool(int(row["is_admin"] or 0)),
            ativo=bool(int(row["ativo"] or 1)),
            casa_id=row["casa_id"],
        )
    return None

@app.before_request
def _csrf_protect():
    if app.config.get("TESTING"):
        if "_csrf_token" not in session: 
            session["_csrf_token"] = secrets.token_hex(16)
        return
        
    if "_csrf_token" not in session:
        session["_csrf_token"] = secrets.token_hex(16)
        
    if request.method == "POST":
        # BUG-CSRF-001 FIX: Caminhos sem CSRF (protegidos por autenticação ou mecanismo próprio)
        # /telegram/webhook: protegido por secret do Telegram
        # /lancar-texto e /lancar-rapido: são share_target do PWA (apenas leitura de texto,
        #   não fazem escrita no banco). A operação financeira real vai por API com X-CSRFToken.
        _CSRF_EXEMPT_PATHS = {"/telegram/webhook", "/lancar-texto", "/lancar-rapido"}
        if request.path in _CSRF_EXEMPT_PATHS:
            # BUG-011 FIX: Verificar Origin para paths sem CSRF (exceto webhook do Telegram)
            if request.path != "/telegram/webhook":
                origin = request.headers.get("Origin", "")
                host = request.host_url.rstrip("/")
                if origin and origin != host:
                    abort(403, description="Origin não autorizado.")
            return
            
        import hmac as _hmac
        token = request.form.get("csrf_token") or request.headers.get("X-CSRFToken") or request.headers.get("X-CSRF-Token")
        expected = session.get("_csrf_token", "")
        if not token or not _hmac.compare_digest(str(token), str(expected)):
            abort(400, description="CSRF token inválido ou ausente.")


@app.context_processor
def inject_csrf():
    return {"csrf_token": session.get("_csrf_token", "")}


@app.context_processor
def inject_tema_cor():
    from flask import session as _session
    tema = "coral"
    try:
        from flask_login import current_user
        if current_user and current_user.is_authenticated:
            cache_key = f"tema_cor_{current_user.id}"
            cache_ts_key = f"tema_cor_ts_{current_user.id}"
            tema = _session.get(cache_key)
            # BUG-018 FIX: TTL de 5 minutos para cache de tema
            import time as _time
            if tema and _session.get(cache_ts_key, 0) < _time.time() - 300:
                tema = None  # expirado
            if not tema:
                with get_db_connection() as conn:
                    row = conn.execute("SELECT tema_cor FROM configuracoes WHERE usuario_id=?", (int(current_user.id),)).fetchone()
                    if row and row["tema_cor"]: 
                        tema = row["tema_cor"]
                _session[cache_key] = tema
                _session[cache_ts_key] = _time.time()
    except Exception as _e:
        _log.warning('[app] Erro em _session[cache_key] = tema: %s', _e)
        import logging as _lg
        _lg.getLogger(__name__).debug("[app] Falha ao carregar tema do usuário: %s", _e)
        
    _TEMAS = {
        "coral": ("#FF385C", "#E31C5F", "rgba(255,56,92,.12)", "rgba(255,56,92,.25)", "255,56,92"),
        "azul":  ("#2563EB", "#1D4ED8", "rgba(37,99,235,.12)",  "rgba(37,99,235,.25)",  "37,99,235"),
        "verde": ("#00A699", "#00877A", "rgba(0,166,153,.12)",  "rgba(0,166,153,.25)",  "0,166,153"),
    }
    brand, brand_dk, brand_lt, brand_border, brand_rgb = _TEMAS.get(tema, _TEMAS["coral"])
    
    return {
        "tema_cor_nome": tema,
        "brand_color": brand,
        "brand_dk_color": brand_dk,
        "brand_lt_color": brand_lt,
        "brand_border_color": brand_border,
        "brand_rgb": brand_rgb,
    }


@app.context_processor
def inject_ui_text():
    return {
        'ui_text': {
            'dashboard': 'Início',
            'orcamento': 'Orçamento',
            'lancar_texto': 'Assistente (texto/IA)',
            'notificacoes': 'Notificações',
            'seguranca': 'Segurança e Senha',
            'config_contas': 'Contas e Cartões',
        }
    }


@app.context_processor
def inject_app_version():
    """FIX GLOBAL-001: Injeta app_version globalmente em todos os templates.
    Evita que cada blueprint precise importar e passar APP_VERSION manualmente.
    Blueprints que já passam app_version continuam funcionando (valor local prevalece).
    """
    return {'app_version': _APP_VERSION}


def _nav_tone_palette(tone: str) -> tuple[str, str]:
    tones = {
        "brand": ("var(--brand-lt)", "var(--brand)"),
        "receita": ("var(--receita-bg)", "var(--receita)"),
        "pendente": ("var(--pendente-bg)", "var(--pendente)"),
        "purple": ("var(--purple-bg)", "var(--purple)"),
        "investido": ("var(--investido-bg)", "var(--investido)"),
        "warning": ("var(--warning-bg)", "var(--warning)"),
        "info": ("rgba(34,158,217,.12)", "#229ED9"),
        "admin": ("#fef3c7", "#d97706"),
        "danger": ("var(--despesa-bg)", "var(--despesa)"),
        "neutral": ("var(--surface-3)", "var(--text-2)"),
    }
    return tones.get(tone or "neutral", tones["neutral"])


@app.context_processor
def inject_ui_navigation():
    from flask_login import current_user

    if not getattr(current_user, "is_authenticated", False):
        return {}

    endpoint = request.endpoint or ""
    is_admin = bool(getattr(current_user, "is_admin", False))

    def build_item(key, label, endpoint_name, icon, *, tone="neutral", href=None,
                   match_endpoints=None, match_prefixes=None, admin_only=False,
                   badge=None, description=None, track_recent=True):
        if admin_only and not is_admin:
            return None
        match_set = {endpoint_name}
        if match_endpoints:
            match_set.update(match_endpoints)
        prefixes = tuple(match_prefixes or ())
        icon_bg, icon_color = _nav_tone_palette(tone)
        target = href or url_for(endpoint_name)
        active = endpoint in match_set or any(endpoint.startswith(p) for p in prefixes)
        return {
            "key": key,
            "label": label,
            "href": target,
            "icon": icon,
            "tone": tone,
            "icon_bg": icon_bg,
            "icon_color": icon_color,
            "active": active,
            "badge": badge,
            "description": description,
            "track_recent": bool(track_recent),
        }

    nav_primary_items = [
        build_item("inicio", "Início", "dashboard.dashboard", "bi-grid-1x2-fill", tone="brand"),
        build_item("lancamentos", "Lançamentos", "lancamentos.lancamentos", "bi-journal-text", tone="brand", match_prefixes=("lancamentos.",)),
        build_item("faturas", "Faturas", "contas.faturas", "bi-credit-card", tone="investido"),
    ]

    nav_mobile_highlights = [
        build_item("novo_lancamento", "Novo lançamento", "lancamentos.lancar", "bi-plus-lg", tone="brand", badge="Atalho", track_recent=False),
        build_item("lancar_agora", "Lançar Agora", "lancamentos.lancar_rapido", "bi-lightning-charge-fill", tone="brand", badge="PWA"),
    ]

    groups = [
        {
            "key": "visao_geral",
            "title": "Visão geral",
            "description": "",
            "items": [
                build_item("orcamento", "Orçamento", "orcamento.orcamento", "bi-bullseye", tone="brand", match_prefixes=("orcamento.",)),
                build_item("notificacoes", "Notificações", "notificacoes.notificacoes", "bi-bell-fill", tone="pendente"),
                build_item("relatorio_mes", "Relatório Mensal", "relatorio.relatorio_mes", "bi-file-earmark-bar-graph", tone="neutral"),
                build_item("relatorio_anual", "Relatório Anual", "relatorio_anual.relatorio_anual", "bi-calendar3", tone="neutral"),
                build_item("auditoria_financeira", "Auditoria Financeira", "dashboard.auditoria", "bi-clipboard-check", tone="info", description="Revisão das suas inconsistências, duplicidades e saldos."),
            ],
        },
        {
            "key": "planejamento",
            "title": "Planejamento",
            "description": "",
            "items": [
                build_item("metas", "Metas", "metas.metas", "bi-star-fill", tone="pendente"),
                build_item("envelopes", "Cofrinhos", "envelopes.envelopes", "bi-envelope-fill", tone="brand"),
                build_item("rateio", "Rateio de Despesas", "split.acertos", "bi-people-fill", tone="purple", match_prefixes=("split.",)),
                build_item("patrimonio", "Patrimônio", "patrimonio.patrimonio_ultimate", "bi-box-seam-fill", tone="receita", match_endpoints={"patrimonio.patrimonio_ultimate"}),
            ],
        },
        {
            "key": "contas_pagamentos",
            "title": "Contas e cartões",
            "description": "",
            "items": [
                build_item("contas_cartoes", "Contas e Cartões", "contas.conta_cartao", "bi-bank2", tone="investido"),
                build_item("qual_cartao", "Simular cartão", "contas.simular_cartao", "bi-calculator-fill", tone="purple", badge="Simulador", description="Comparador de prazo entre cartões, separado da visão de saldos."),
                build_item("gerenciar_contas", "Gerenciar Contas e Cartões", "config.index_contas", "bi-pencil-square", tone="investido"),
                build_item("transferencias", "Transferir entre Contas", "contas.transferencias", "bi-arrow-left-right", tone="receita"),
                build_item("assinaturas", "Recorrências", "patrimonio.recorrentes", "bi-arrow-repeat", tone="neutral"),
                build_item("financiamentos", "Financiamentos", "financiamento.financiamentos", "bi-bank", tone="brand"),
                build_item("consorcios", "Consórcios", "consorcio.consorcios", "bi-people-fill", tone="investido"),
            ],
        },
        {
            "key": "inteligencia",
            "title": "Inteligência",
            "description": "",
            "items": [
                build_item("assistente_ia", "Assistente IA", "assistente.assistente", "bi-robot", tone="brand"),
                build_item("lancar_texto", "Assistente (texto/IA)", "lancar_texto.lancar_texto", "bi-chat-dots-fill", tone="receita"),
                build_item("ocr", "Assistente (foto/OCR)", "ocr_recibo.analisar", "bi-receipt", tone="purple"),
                build_item("importacao", "Importar arquivo", "importacao.importar", "bi-cloud-download", tone="neutral", match_prefixes=("importacao.",)),
            ],
        },
        {
            "key": "conta_preferencias",
            "title": "Conta e preferências",
            "description": "",
            "items": [
                build_item("configuracoes", "Conta, Preferências e Automações", "config.config", "bi-gear-fill", tone="neutral"),
                build_item("seguranca", "Segurança e Senha", "auth.alterar_senha", "bi-key-fill", tone="neutral"),
                build_item("autenticacao_2fa", "Autenticação em 2 Fatores", "auth.configurar_2fa", "bi-phone-fill", tone="danger"),
                build_item("categorias", "Categorias e Subcategorias", "config.categorias", "bi-tags-fill", tone="neutral"),
                build_item("regras", "Regras de Automação", "config.regras", "bi-cpu", tone="neutral"),
                build_item("implantacao", "Implantação e Saldos Iniciais", "config.implantacao_inicial", "bi-clipboard-data-fill", tone="brand", badge="Avançado"),
                build_item("telegram", "Integração Telegram", "telegram_bot.pagina_configurar", "bi-telegram", tone="info", badge="App"),
            ],
        },
    ]

    admin_group = {
        "key": "administracao_sistema",
        "title": "Administração",
        "description": "",
        "admin_only": True,
        "items": [
            build_item("admin_painel", "Administração do Sistema", "admin.index", "bi-shield-lock-fill", tone="admin", admin_only=True),
            build_item("admin_logs", "Logs do Sistema", "admin.logs", "bi-terminal-fill", tone="admin", admin_only=True),
        ],
    }
    if is_admin:
        groups.append(admin_group)

    groups = [
        {
            **group,
            "items": [item for item in group["items"] if item],
        }
        for group in groups
        if any(group.get("items") or [])
    ]

    nav_more_active = any(item["active"] for group in groups for item in group["items"])
    nav_recent_catalog = {
        item["key"]: {
            "label": item["label"],
            "href": item["href"],
            "icon": item["icon"],
            "tone": item["tone"],
            "icon_bg": item["icon_bg"],
            "icon_color": item["icon_color"],
            "track_recent": item["track_recent"],
        }
        for group in groups
        for item in group["items"]
    }
    for item in nav_primary_items + nav_mobile_highlights:
        if item and item["track_recent"]:
            nav_recent_catalog[item["key"]] = {
                "label": item["label"],
                "href": item["href"],
                "icon": item["icon"],
                "tone": item["tone"],
                "icon_bg": item["icon_bg"],
                "icon_color": item["icon_color"],
                "track_recent": item["track_recent"],
            }

    return {
        "nav_primary_items": nav_primary_items,
        "nav_mobile_highlights": nav_mobile_highlights,
        "nav_more_groups": groups,
        "nav_more_active": nav_more_active,
        "nav_recent_catalog": nav_recent_catalog,
    }


@app.route('/sw.js')
def service_worker():
    response = send_from_directory(app.static_folder, 'sw.js', mimetype='application/javascript')
    response.headers['Service-Worker-Allowed'] = '/'
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return response


@app.route('/manifest.json')
def manifest():
    """Manifest dinâmico: injeta a cor do tema do usuário para que o ícone
    instalado na tela inicial reflita o tema escolhido."""
    from flask import session as _sess, jsonify as _jsonify
    _TEMAS_MANIFEST = {
        "coral": ("#FF385C", "#FF385C"),
        "azul":  ("#2563EB", "#1E40AF"),
        "verde": ("#00A699", "#005F58"),
    }
    tema = "coral"
    try:
        from flask_login import current_user
        if current_user and current_user.is_authenticated:
            cache_key = f"tema_cor_{current_user.id}"
            tema = _sess.get(cache_key, "coral") or "coral"
    except Exception:
        pass
    brand_color, bg_color = _TEMAS_MANIFEST.get(tema, _TEMAS_MANIFEST["coral"])

    manifest_data = {
        "name": "FinançasPro",
        "short_name": "FinançasPro",
        "description": "Controle financeiro pessoal com lançamento rápido e planejamento inteligente.",
        "start_url": "/lancar-rapido?source=pwa",
        "scope": "/",
        "display": "standalone",
        "display_override": ["standalone", "minimal-ui"],
        "orientation": "portrait-primary",
        "background_color": bg_color,
        "theme_color": brand_color,
        "lang": "pt-BR",
        "dir": "ltr",
        "id": "/financas-pro",
        "prefer_related_applications": False,
        "icons": [
            {"src": "/static/icons/icon-72.png",           "sizes": "72x72",   "type": "image/png", "purpose": "any"},
            {"src": "/static/icons/icon-96.png",           "sizes": "96x96",   "type": "image/png", "purpose": "any"},
            {"src": "/static/icons/icon-128.png",          "sizes": "128x128", "type": "image/png", "purpose": "any"},
            {"src": "/static/icons/icon-144.png",          "sizes": "144x144", "type": "image/png", "purpose": "any"},
            {"src": "/static/icons/icon-152.png",          "sizes": "152x152", "type": "image/png", "purpose": "any"},
            {"src": "/static/icons/icon-180.png",          "sizes": "180x180", "type": "image/png", "purpose": "any"},
            {"src": "/static/icons/icon-192.png",          "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": "/static/icons/icon-192-maskable.png", "sizes": "192x192", "type": "image/png", "purpose": "maskable"},
            {"src": "/static/icons/icon-256.png",          "sizes": "256x256", "type": "image/png", "purpose": "any"},
            {"src": "/static/icons/icon-384.png",          "sizes": "384x384", "type": "image/png", "purpose": "any"},
            {"src": "/static/icons/icon-512.png",          "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": "/static/icons/icon-512-maskable.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
        "screenshots": [
            {"src": "/static/splash/splash-750x1334.png", "sizes": "750x1334", "type": "image/png", "form_factor": "narrow"}
        ],
        "shortcuts": [
            {
                "name": "Lançar Agora",
                "short_name": "⚡ Lançar",
                "description": "Registre um gasto ou receita rapidamente",
                "url": "/lancar-rapido?source=shortcut",
                "icons": [{"src": "/static/icons/icon-96.png", "sizes": "96x96"}]
            },
            {
                "name": "Extrato",
                "short_name": "📋 Extrato",
                "description": "Ver histórico de lançamentos",
                "url": "/lancamentos?source=shortcut",
                "icons": [{"src": "/static/icons/icon-96.png", "sizes": "96x96"}]
            },
            {
                "name": "Orçamento",
                "short_name": "📊 Orçamento",
                "description": "Planejar e controlar gastos por categoria",
                "url": "/orcamento?source=shortcut",
                "icons": [{"src": "/static/icons/icon-96.png", "sizes": "96x96"}]
            },
        ],
        "share_target": {
            "action": "/lancar-rapido?aba=assistente&share=1",
            "method": "POST",
            "enctype": "multipart/form-data",
            "params": {"title": "title", "text": "text", "url": "url"}
        }
    }
    import json as _json
    response = app.response_class(
        response=_json.dumps(manifest_data, ensure_ascii=False, indent=2),
        mimetype='application/manifest+json'
    )
    response.headers['Cache-Control'] = 'no-cache, must-revalidate'
    return response


@app.route('/offline')
def offline():
    # BUG-OFFLINE-001 FIX: Usa template dedicado para facilitar manutenção e theming
    from flask import render_template
    return render_template('offline.html')


app.register_blueprint(auth_bp)
app.register_blueprint(casa_bp)
app.register_blueprint(dashboard_bp)
app.register_blueprint(lancamentos_bp)
app.register_blueprint(orcamento_bp)
app.register_blueprint(contas_bp)
app.register_blueprint(importacao_bp)
app.register_blueprint(patrimonio_bp)
app.register_blueprint(config_bp)
app.register_blueprint(relatorio_bp)
app.register_blueprint(metas_bp)
app.register_blueprint(assistente_bp)
app.register_blueprint(push_bp)
app.register_blueprint(cotacoes_bp)
app.register_blueprint(split_bp)
app.register_blueprint(envelopes_bp)
app.register_blueprint(lancar_texto_bp)
app.register_blueprint(admin_bp)
app.register_blueprint(notificacoes_bp)
app.register_blueprint(telegram_bp)
app.register_blueprint(relatorio_anual_bp)
app.register_blueprint(moedas_bp)
app.register_blueprint(ocr_recibo_bp)
app.register_blueprint(financiamento_bp)
app.register_blueprint(consorcio_bp)

with app.app_context():
    iniciar_banco_automatico()
    _ensure_telegram_schema()  # v37-patch: garante schema telegram

if os.environ.get("DISABLE_SCHEDULER", "0") != "1":
    _run_prod  = os.environ.get("RUN_SCHEDULER", "0") == "1"
    _run_dev   = (os.environ.get("FLASK_DEBUG", "0") == "1"
                  and os.environ.get("WERKZEUG_RUN_MAIN") == "true")
    if _run_prod or _run_dev:
        try:
            from blueprints.backup_scheduler import init_scheduler  # import único
            init_scheduler(app)
        except Exception as _e:
            logging.getLogger(__name__).warning("[v53-stable] Scheduler não iniciado: %s", _e)

# FIX GLOBAL-001: import movido para o topo do arquivo (linha ~21)
# from settings import APP_VERSION as _APP_VERSION  # movido

@app.route('/favicon.ico')
def favicon():
    from flask import send_from_directory
    return send_from_directory(app.static_folder, 'favicon.ico', mimetype='image/vnd.microsoft.icon')

@app.route('/api/client-log', methods=['POST'])
@_rate_limit('30 per minute')
def api_client_log():
    try:
        payload = request.get_json(silent=True) or {}
        level = str(payload.get('level') or 'error').strip().lower()
        logger = logging.getLogger('frontend')
        log_fn = getattr(logger, level, logger.error) if level in {'debug', 'info', 'warning', 'error', 'critical'} else logger.error
        message = str(payload.get('message') or 'Erro de front-end sem mensagem')[:500]
        href = str(payload.get('href') or request.referrer or request.path)[:400]
        source = str(payload.get('source') or 'browser')[:300]
        stack = str(payload.get('stack') or '')[:4000]
        line = payload.get('line')
        col = payload.get('col')
        ua = (request.headers.get('User-Agent') or '')[:240]
        log_fn('front-end | %s | href=%s | source=%s | line=%s | col=%s | ua=%s | stack=%s', message, href, source, line, col, ua, stack)
    except Exception as _e:
        logging.getLogger('frontend').exception('Falha ao registrar erro de front-end: %s', _e)
    return Response(status=204)


@app.route('/api/csrf-token')
def api_csrf_token():
    """Endpoint leve para o Service Worker obter um CSRF token fresco antes de sincronizar a fila offline."""
    from flask import jsonify, session as _session
    import secrets as _secrets
    if '_csrf_token' not in _session:
        _session['_csrf_token'] = _secrets.token_hex(16)
    return jsonify({'csrf_token': _session.get('_csrf_token', '')})


@app.route('/health')
def health_check():
    from flask import jsonify
    return jsonify({"status": "ok", "version": _APP_VERSION})

if __name__ == "__main__":
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(debug=debug)