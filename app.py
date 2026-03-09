from __future__ import annotations

import logging
import os
import sys
import secrets

# Adiciona blueprints/ ao sys.path para imports funcionarem corretamente
_blueprints_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "blueprints")
if _blueprints_dir not in sys.path:
    sys.path.insert(0, _blueprints_dir)

from flask import Flask, abort, request, session, send_from_directory
from flask_login import LoginManager

from database import get_db_connection, iniciar_banco_automatico, _ensure_telegram_schema
from models import User
from settings import APP_SECRET

# Sistema de logging centralizado
from blueprints.app_logger import init_logging

# Blueprints
from blueprints.auth import bp as auth_bp, _init_limiter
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
from blueprints.split import bp as split_bp
from blueprints.envelopes import bp as envelopes_bp
from blueprints.lancar_texto import bp as lancar_texto_bp
from blueprints.admin import bp as admin_bp
from blueprints.telegram_bot import bp as telegram_bp

app = Flask(__name__)
app.secret_key = APP_SECRET

init_logging(app)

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
    cache = None


def _fmt_brl(value):
    try:
        if value is None: 
            return "R$ 0,00"
        v = float(value)
    except Exception: 
        return "R$ 0,00"
        
    s = f"{abs(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{'-' if v < 0 else ''}R$ {s}"


def _fmt_num(value, dec=2):
    try:
        if value is None: 
            return "0"
        v = float(value)
    except Exception: 
        return "0"
    return f"{v:,.{int(dec)}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _fmt_pct(value, dec=1):
    try:
        if value is None: 
            return "—"
        v = float(value)
    except Exception: 
        return "—"
    return _fmt_num(v, dec) + "%"

app.jinja_env.filters["brl"] = _fmt_brl
app.jinja_env.filters["num"] = _fmt_num
app.jinja_env.filters["pct"] = _fmt_pct
app.jinja_env.filters["abs"] = lambda v: abs(float(v or 0))

try: 
    max_mb = int(os.environ.get("MAX_UPLOAD_MB", "8"))
except Exception: 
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
        "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com; "
        "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com https://cdnjs.cloudflare.com; "
        "font-src 'self' https://fonts.gstatic.com https://cdnjs.cloudflare.com https://cdn.jsdelivr.net data:; "
        "img-src 'self' data: blob: https:; "
        "connect-src 'self' https://cdn.jsdelivr.net https://fonts.googleapis.com https://fonts.gstatic.com; "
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
        if request.path == "/telegram/webhook": 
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
            tema = _session.get(cache_key)
            if not tema:
                with get_db_connection() as conn:
                    row = conn.execute("SELECT tema_cor FROM configuracoes WHERE usuario_id=?", (int(current_user.id),)).fetchone()
                    if row and row["tema_cor"]: 
                        tema = row["tema_cor"]
                _session[cache_key] = tema
    except Exception as _e:
        import logging as _lg
        _lg.getLogger(__name__).debug("[app] Falha ao carregar tema do usuário: %s", _e)
        
    _TEMAS = {
        "coral": ("#FF385C", "#E31C5F", "rgba(255,56,92,.12)", "rgba(255,56,92,.25)"),
        "azul":  ("#2563EB", "#1D4ED8", "rgba(37,99,235,.12)",  "rgba(37,99,235,.25)"),
        "verde": ("#00A699", "#00877A", "rgba(0,166,153,.12)",  "rgba(0,166,153,.25)"),
    }
    brand, brand_dk, brand_lt, brand_border = _TEMAS.get(tema, _TEMAS["coral"])
    
    return {
        "tema_cor_nome": tema, 
        "brand_color": brand, 
        "brand_dk_color": brand_dk, 
        "brand_lt_color": brand_lt, 
        "brand_border_color": brand_border
    }


@app.route('/sw.js')
def service_worker():
    response = send_from_directory(app.static_folder, 'sw.js', mimetype='application/javascript')
    response.headers['Service-Worker-Allowed'] = '/'
    response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
    return response


@app.route('/manifest.json')
def manifest():
    response = send_from_directory(app.static_folder, 'manifest.json', mimetype='application/manifest+json')
    response.headers['Cache-Control'] = 'public, max-age=3600, must-revalidate'
    return response


@app.route('/offline')
def offline():
    from flask import render_template_string
    return render_template_string("""
    <!DOCTYPE html><html lang="pt-BR">
    <head>
      <meta charset="UTF-8"><meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Sem conexão — Finanças Pro</title>
      <style>
        *{box-sizing:border-box}
        body{font-family:-apple-system,sans-serif;display:flex;align-items:center;justify-content:center;min-height:100vh;background:#F7F7F7;margin:0;padding:1rem;}
        .box{text-align:center;padding:2rem 1.5rem;background:#fff;border-radius:16px;box-shadow:0 4px 16px rgba(0,0,0,.10);max-width:360px;width:100%;}
        .icon{font-size:3rem;margin-bottom:1rem;}
        h2{color:#FF385C;margin:0 0 .5rem;font-size:1.4rem;}
        p{color:#717171;margin:0 0 1.5rem;font-size:.95rem;line-height:1.5;}
        button{padding:.7rem 1.8rem;background:#FF385C;color:#fff;border:none;border-radius:8px;cursor:pointer;font-size:1rem;font-weight:600;}
        button:hover{background:#E31C5F;}
      </style>
    </head>
    <body>
      <div class="box">
        <div class="icon">📡</div>
        <h2>Sem conexão</h2>
        <p>Você está offline. Verifique sua conexão e tente novamente.</p>
        <button onclick="location.reload()">Tentar novamente</button>
      </div>
    </body>
    </html>
    """)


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

with app.app_context():
    iniciar_banco_automatico()
    _ensure_telegram_schema()  # v37-patch: garante schema telegram

if os.environ.get("RUN_SCHEDULER", "0") == "1" and os.environ.get("DISABLE_SCHEDULER", "0") != "1":
    try:
        from blueprints.backup_scheduler import init_scheduler
        init_scheduler(app)
    except Exception as _e:
        logging.getLogger(__name__).warning("[v33] Scheduler não iniciado: %s", _e)
elif os.environ.get("FLASK_DEBUG", "0") == "1" and os.environ.get("DISABLE_SCHEDULER", "0") != "1":
    if os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        try:
            from blueprints.backup_scheduler import init_scheduler
            init_scheduler(app)
        except Exception as _e:
            logging.getLogger(__name__).warning("[v33] Scheduler não iniciado (dev): %s", _e)

from settings import APP_VERSION as _APP_VERSION

@app.route('/health')
def health_check():
    from flask import jsonify
    return jsonify({"status": "ok", "version": _APP_VERSION})

# =========================================================================
# ROTAS SECRETAS DE HOMOLOGAÇÃO (E2E TEST) - ACESSO APENAS PARA O ADMIN
# =========================================================================
from flask import redirect, url_for
from flask_login import current_user

@app.route('/injetar-testes')
@login_required
def injetar_testes():
    # Proteção de Segurança: Só você (o dono/admin) pode rodar isso
    if not current_user.is_admin:
        return "Acesso Negado. Apenas o Administrador pode gerar dados de teste.", 403
    
    try:
        import e2e_tester
        e2e_tester.injetar_dados_teste()
        return """
        <div style='font-family: sans-serif; padding: 40px; text-align: center;'>
            <h2 style='color: #00A699;'>✅ Ambiente de Homologação Criado com Sucesso!</h2>
            <p>Foram geradas contas de teste, cartões, categorias e dezenas de transações.</p>
            <p><b>Credenciais criadas:</b></p>
            <ul style='list-style: none; padding: 0;'>
                <li>Admin: <code>admin@homologacao.financaspro</code></li>
                <li>Usuário: <code>user@homologacao.financaspro</code></li>
                <li>Senha Padrão: <code>Teste@123</code></li>
            </ul>
            <br>
            <a href='/dashboard' style='background: #EA1D2C; color: white; padding: 10px 20px; text-decoration: none; border-radius: 8px; font-weight: bold;'>Voltar ao Sistema</a>
        </div>
        """
    except Exception as e:
        return f"<h2 style='color: red; font-family: sans-serif;'>❌ Erro ao injetar dados: {str(e)}</h2>"

@app.route('/limpar-testes')
@login_required
def limpar_testes():
    if not current_user.is_admin:
        return "Acesso Negado.", 403
    
    try:
        import e2e_tester
        e2e_tester.limpar_dados_teste()
        return """
        <div style='font-family: sans-serif; padding: 40px; text-align: center;'>
            <h2 style='color: #EA1D2C;'>🗑️ Ambiente de Homologação Limpo!</h2>
            <p>Todos os dados falsos, transações, cartões e contas de teste foram apagados definitivamente.</p>
            <a href='/dashboard' style='background: #111827; color: white; padding: 10px 20px; text-decoration: none; border-radius: 8px; font-weight: bold;'>Voltar ao Sistema</a>
        </div>
        """
    except Exception as e:
        return f"<h2 style='color: red; font-family: sans-serif;'>❌ Erro ao limpar dados: {str(e)}</h2>"

if __name__ == "__main__":
    debug = os.environ.get("FLASK_DEBUG", "0") == "1"
    app.run(debug=debug)