from __future__ import annotations


import logging
_log = logging.getLogger(__name__)
import smtplib
import ssl
from email.mime.text import MIMEText
from datetime import datetime, timedelta, timezone

import pyotp
import qrcode
import io, base64

from urllib.parse import urlparse, urljoin

from flask import Blueprint, flash, redirect, render_template, request, session, url_for, jsonify
from flask_login import login_required, login_user, logout_user, current_user
from werkzeug.security import check_password_hash, generate_password_hash

from database import get_db_connection
from models import User
from common import registrar_auditoria

bp = Blueprint("auth", __name__)
logger = logging.getLogger(__name__)

# ── Rate limiter ──────────────────────────────────────────────────────────
_limiter = None

def _init_limiter(app) -> None:
    global _limiter
    try:
        from flask_limiter import Limiter
        from flask_limiter.util import get_remote_address
        import os as _os
        _redis_url = _os.environ.get("REDIS_URL", "").strip()
        _storage_uri = _redis_url if _redis_url else "memory://"
        _limiter = Limiter(app=app, key_func=get_remote_address, default_limits=[], storage_uri=_storage_uri)
    except Exception as _e:
        _log.warning('[auth] Rate limiter não iniciado: %s', _e)
        _limiter = None

def _rate_limit(limit_str: str):
    def decorator(f):
        if _limiter:
            return _limiter.limit(limit_str)(f)
        return f
    return decorator

def _validar_email(email: str) -> bool:
    import re as _re
    return bool(_re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', email))


def _url_next_segura(next_url: str | None) -> str:
    if not next_url:
        return url_for("dashboard.dashboard")
    parsed = urlparse(next_url)
    if parsed.scheme or parsed.netloc:
        return url_for("dashboard.dashboard")
    return next_url


def _validar_senha(senha: str):
    import re as _re
    if not senha or len(senha) < 8:
        return "A senha deve ter pelo menos 8 caracteres."
    if not _re.search(r'[A-Z]', senha):
        return "A senha deve conter pelo menos uma letra maiúscula."
    if not _re.search(r'[a-z]', senha):
        return "A senha deve conter pelo menos uma letra minúscula."
    if not _re.search(r'[0-9]', senha):
        return "A senha deve conter pelo menos um número."
    if not _re.search(r"[^A-Za-z0-9]", senha):
        return "A senha deve conter pelo menos um caractere especial (!@#$%...)."
    _senhas_comuns = {'password', '12345678', 'qwerty123', 'admin123', '87654321', 'password1', 'abc12345'}
    if senha.lower() in _senhas_comuns:
        return "Esta senha é muito comum. Escolha uma mais segura."
    return None


# ── Login ─────────────────────────────────────────────────────────────────
@bp.route("/login", methods=["GET", "POST"])
@_rate_limit("20 per minute")
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.dashboard"))
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        senha = request.form.get("senha") or ""
        if not _validar_email(email):
            flash("E-mail ou senha incorretos.", "danger")
            return redirect(url_for("auth.login"))
        with get_db_connection() as conn:
            u = conn.execute("SELECT * FROM usuarios WHERE LOWER(email)=?", (email,)).fetchone()
            if not u or not check_password_hash(u["senha"], senha):
                flash("E-mail ou senha incorretos.", "danger")
                return redirect(url_for("auth.login"))
            if int(u["ativo"] if u["ativo"] is not None else 1) == 0:
                flash("Sua conta está desativada. Entre em contato com o administrador.", "danger")
                return redirect(url_for("auth.login"))
            fa = conn.execute("SELECT * FROM usuario_2fa WHERE usuario_id=? AND ativo=1", (u["id"],)).fetchone()
            if fa:
                session["2fa_uid"] = u["id"]
                session["2fa_remember"] = bool(request.form.get("lembrar"))
                session["2fa_next"] = _url_next_segura(request.args.get("next"))
                return redirect(url_for("auth.login_2fa"))
            user = User(u["id"], u["nome"], u["email"],
                        is_admin=bool(int(u["is_admin"] if u["is_admin"] is not None else 0)),
                        ativo=True,
                        casa_id=u["casa_id"] if "casa_id" in u.keys() else None)
            login_user(user, remember=bool(request.form.get("lembrar")))
            registrar_auditoria(conn, u["id"], "login", request=request)
            conn.commit()
        return redirect(_url_next_segura(request.args.get("next")))
    return render_template("login.html")


# ── 2FA ───────────────────────────────────────────────────────────────────
@bp.route("/login/2fa", methods=["GET", "POST"])
@_rate_limit("5 per minute")
def login_2fa():
    uid = session.get("2fa_uid")
    if not uid:
        session.pop("2fa_remember", None)
        session.pop("2fa_next", None)
        return redirect(url_for("auth.login"))
    if request.method == "POST":
        codigo = (request.form.get("codigo") or "").strip()
        with get_db_connection() as conn:
            fa = conn.execute("SELECT secret FROM usuario_2fa WHERE usuario_id=? AND ativo=1", (uid,)).fetchone()
            if not fa or not pyotp.TOTP(fa["secret"]).verify(codigo, valid_window=1):
                flash("Código inválido ou expirado.", "danger")
                return redirect(url_for("auth.login_2fa"))
            u = conn.execute("SELECT * FROM usuarios WHERE id=?", (uid,)).fetchone()
            if int(u["ativo"] if u["ativo"] is not None else 1) == 0:
                flash("Sua conta está desativada. Entre em contato com o administrador.", "danger")
                session.pop("2fa_uid", None)
                return redirect(url_for("auth.login"))
            user = User(u["id"], u["nome"], u["email"],
                        is_admin=bool(int(u["is_admin"] if u["is_admin"] is not None else 0)),
                        ativo=True,
                        casa_id=u["casa_id"] if "casa_id" in u.keys() else None)
            remember = bool(session.get("2fa_remember"))
            next_url = _url_next_segura(session.get("2fa_next"))
            login_user(user, remember=remember)
            registrar_auditoria(conn, uid, "login_2fa", request=request)
            conn.commit()
        session.pop("2fa_uid", None)
        session.pop("2fa_remember", None)
        session.pop("2fa_next", None)
        return redirect(next_url)
    return render_template("login_2fa.html")


# ── Registro ──────────────────────────────────────────────────────────────
@bp.route("/registrar", methods=["GET", "POST"])
@_rate_limit("5 per minute")
def registrar():
    from settings import INVITE_CODE, REGISTRO_ABERTO

    if not REGISTRO_ABERTO and not INVITE_CODE:
        flash("O cadastro de novos usuários está desabilitado. Entre em contato com o administrador.", "warning")
        return redirect(url_for("auth.login"))

    if request.method == "POST":
        nome  = (request.form.get("nome")  or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        senha = request.form.get("senha") or ""

        if not _validar_email(email):
            flash("E-mail inválido. Verifique o endereço informado.", "warning")
            return redirect(url_for("auth.registrar"))

        if INVITE_CODE:
            codigo_informado = (request.form.get("invite_code") or "").strip()
            if codigo_informado != INVITE_CODE:
                flash("Código de convite inválido.", "danger")
                return redirect(url_for("auth.registrar"))

        err = _validar_senha(senha)
        if err:
            flash(err, "warning")
            return redirect(url_for("auth.registrar"))
        with get_db_connection() as conn:
            if conn.execute("SELECT id FROM usuarios WHERE LOWER(email)=?", (email,)).fetchone():
                flash("E-mail já cadastrado.", "warning")
                return redirect(url_for("auth.registrar"))
            total_usuarios = conn.execute("SELECT COUNT(*) AS c FROM usuarios").fetchone()["c"]
            novo_is_admin = 1 if total_usuarios == 0 else 0
            conn.execute(
                "INSERT INTO usuarios (nome, email, senha, is_admin, ativo) VALUES (?,?,?,?,1)",
                (nome, email, generate_password_hash(senha), novo_is_admin)
            )
            conn.commit()
            u = conn.execute("SELECT * FROM usuarios WHERE LOWER(email)=?", (email,)).fetchone()
            user = User(u["id"], u["nome"], u["email"],
                        is_admin=bool(novo_is_admin), ativo=True)
            login_user(user)
            registrar_auditoria(conn, u["id"], "registro", request=request)
            conn.commit()
            if novo_is_admin:
                flash("👑 Você é o primeiro usuário — sua conta recebeu privilégios de administrador.", "info")
        return redirect(url_for("dashboard.dashboard"))
    return render_template("registrar.html", invite_obrigatorio=bool(INVITE_CODE))


# ── Alterar Senha / Logout ────────────────────────────────────────────────
@bp.route("/alterar-senha", methods=["GET", "POST"])
@login_required
def alterar_senha():
    if request.method == "POST":
        senha_atual = request.form.get("senha_atual") or ""
        nova_senha  = request.form.get("nova_senha")  or ""
        confirmar   = request.form.get("confirmar")   or ""
        uid = int(current_user.id)
        with get_db_connection() as conn:
            u = conn.execute("SELECT senha FROM usuarios WHERE id=?", (uid,)).fetchone()
            if not u or not check_password_hash(u["senha"], senha_atual):
                flash("Senha atual incorreta.", "danger")
                return redirect(url_for("auth.alterar_senha"))
            if nova_senha != confirmar:
                flash("A nova senha e a confirmação não coincidem.", "warning")
                return redirect(url_for("auth.alterar_senha"))
            err = _validar_senha(nova_senha)
            if err:
                flash(err, "warning")
                return redirect(url_for("auth.alterar_senha"))
            conn.execute("UPDATE usuarios SET senha=? WHERE id=?",
                         (generate_password_hash(nova_senha), uid))
            registrar_auditoria(conn, uid, "alterar_senha", request=request)
            conn.commit()
        flash("Senha alterada com sucesso!", "success")
        return redirect(url_for("config.config"))
    return render_template("alterar_senha.html")


@bp.route("/logout", methods=["POST"])
@login_required
def logout():
    with get_db_connection() as conn:
        registrar_auditoria(conn, int(current_user.id), "logout", request=request)
        conn.commit()
    logout_user()
    return redirect(url_for("auth.login"))


# ── Recuperação de senha ──────────────────────────────────────────────────
@bp.route("/recuperar-senha", methods=["GET", "POST"])
@_rate_limit("5 per minute")
def recuperar_senha():
    if request.method == "POST":
        email = (request.form.get("email") or "").strip().lower()
        with get_db_connection() as conn:
            u = conn.execute("SELECT id FROM usuarios WHERE LOWER(email)=?", (email,)).fetchone()
            if u:
                import secrets as _sec
                token = _sec.token_urlsafe(32)
                expira = (datetime.now(timezone.utc) + timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
                conn.execute(
                    "INSERT INTO senha_tokens (usuario_id, token, expira_em) VALUES (?,?,?)",
                    (u["id"], token, expira)
                )
                conn.execute(
                    "DELETE FROM senha_tokens WHERE usado = 1 OR expira_em <= datetime('now')"
                )
                conn.commit()
                _enviar_email_recuperacao(email, token)
        flash("Se o e-mail estiver cadastrado, você receberá um link de recuperação em breve.", "info")
        return redirect(url_for("auth.login"))
    return render_template("recuperar_senha.html")


@bp.route("/redefinir-senha/<token>", methods=["GET", "POST"])
@_rate_limit("10 per minute")
def redefinir_senha(token: str):
    with get_db_connection() as conn:
        tk = conn.execute(
            """SELECT * FROM senha_tokens WHERE token=? AND usado=0
               AND expira_em > datetime('now')""",
            (token,)
        ).fetchone()
        if not tk:
            flash("Link inválido ou expirado.", "danger")
            return redirect(url_for("auth.login"))
        if request.method == "POST":
            nova = request.form.get("senha") or ""
            err = _validar_senha(nova)
            if err:
                flash(err, "warning")
                return redirect(request.url)
            conn.execute(
                "UPDATE usuarios SET senha=? WHERE id=?",
                (generate_password_hash(nova), tk["usuario_id"])
            )
            conn.execute("UPDATE senha_tokens SET usado=1 WHERE id=?", (tk["id"],))
            conn.commit()
            flash("Senha redefinida com sucesso! Faça login.", "success")
            return redirect(url_for("auth.login"))
    return render_template("redefinir_senha.html", token=token)


def _enviar_email_recuperacao(email: str, token: str) -> None:
    from settings import SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, SMTP_FROM, APP_BASE_URL, SMTP_USE_SSL
    if not SMTP_HOST or not SMTP_USER:
        logger.error(
            "[SMTP] Recuperação de senha: SMTP_HOST ou SMTP_USER não configurados. "
            "Defina as variáveis SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS e SMTP_FROM "
            "nas variáveis de ambiente do servidor."
        )
        return
    try:
        # Usa APP_BASE_URL se existir. Se não, usa a URL inteligente do Flask (request.host_url)
        base = (APP_BASE_URL or request.host_url).rstrip("/")
        link = f"{base}/redefinir-senha/{token}"
        corpo = (
            f"Olá!\n\n"
            f"Você (ou alguém) solicitou a redefinição de senha da sua conta no FinançasPro.\n\n"
            f"Clique no link abaixo para criar uma nova senha:\n\n"
            f"{link}\n\n"
            f"⚠️ Este link expira em 1 hora.\n\n"
            f"Se você não solicitou a redefinição, ignore este e-mail com segurança.\n"
            f"Sua senha não será alterada a menos que você clique no link acima.\n\n"
            f"— Equipe FinançasPro"
        )
        msg = MIMEText(corpo, "plain", "utf-8")
        msg["Subject"] = "FinançasPro — Redefinição de Senha"
        msg["From"]    = SMTP_FROM
        msg["To"]      = email

        if SMTP_USE_SSL:
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=context) as s:
                s.login(SMTP_USER, SMTP_PASS)
                s.sendmail(SMTP_FROM, [email], msg.as_string())
        else:
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT) as s:
                s.ehlo()
                s.starttls()
                s.ehlo()
                s.login(SMTP_USER, SMTP_PASS)
                s.sendmail(SMTP_FROM, [email], msg.as_string())

        logger.info("[SMTP] E-mail de recuperação enviado para %s", email)
    except smtplib.SMTPAuthenticationError:
        logger.error(
            "[SMTP] Falha de autenticação ao enviar e-mail para %s. "
            "Verifique SMTP_USER e SMTP_PASS.", email
        )
    except smtplib.SMTPConnectError:
        logger.error(
            "[SMTP] Não foi possível conectar ao servidor %s:%s.",
            SMTP_HOST, SMTP_PORT
        )
    except Exception as exc:
        logger.error("[SMTP] Erro inesperado ao enviar e-mail para %s: %s", email, type(exc).__name__)
        logger.debug("[SMTP] Stack trace completo:", exc_info=True)


# ── 2FA Setup ─────────────────────────────────────────────────────────────
@bp.route("/configurar-2fa", methods=["GET", "POST"])
@login_required
def configurar_2fa():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        fa = conn.execute("SELECT * FROM usuario_2fa WHERE usuario_id=?", (uid,)).fetchone()
        if request.method == "POST":
            acao = request.form.get("acao")
            if acao == "ativar":
                secret = request.form.get("secret") or ""
                codigo = (request.form.get("codigo") or "").strip()
                if not pyotp.TOTP(secret).verify(codigo, valid_window=1):
                    flash("Código inválido. Tente novamente.", "danger")
                    return redirect(url_for("auth.configurar_2fa"))
                if fa:
                    conn.execute("UPDATE usuario_2fa SET secret=?, ativo=1 WHERE usuario_id=?", (secret, uid))
                else:
                    conn.execute("INSERT INTO usuario_2fa (usuario_id, secret, ativo) VALUES (?,?,1)", (uid, secret))
                conn.commit()
                flash("2FA ativado com sucesso!", "success")
                return redirect(url_for("config.config"))
            elif acao == "desativar":
                conn.execute("UPDATE usuario_2fa SET ativo=0 WHERE usuario_id=?", (uid,))
                conn.commit()
                flash("2FA desativado.", "info")
                return redirect(url_for("config.config"))

        u = conn.execute("SELECT email FROM usuarios WHERE id=?", (uid,)).fetchone()
        secret = fa["secret"] if fa else pyotp.random_base32()
        totp = pyotp.TOTP(secret)
        uri = totp.provisioning_uri(name=u["email"], issuer_name="FinançasPro")
        qr_img = qrcode.make(uri)
        buf = io.BytesIO()
        qr_img.save(buf, format="PNG")
        qr_b64 = base64.b64encode(buf.getvalue()).decode()
        fa_ativo = bool(fa and fa["ativo"])
    return render_template("configurar_2fa.html",
                           secret=secret, qr_b64=qr_b64,
                           fa_ativo=fa_ativo)