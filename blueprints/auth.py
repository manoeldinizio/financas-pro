from __future__ import annotations

import logging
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
from common import registrar_auditoria  # BUG-005 v45: era importado inline 5x

bp = Blueprint("auth", __name__)
logger = logging.getLogger(__name__)

# ── Rate limiter ──────────────────────────────────────────────────────────
_limiter = None

def _init_limiter(app) -> None:
    global _limiter
    try:
        from flask_limiter import Limiter
        from flask_limiter.util import get_remote_address
        # BUG-L01 FIX v33: storage_uri explícito suprime UserWarning do Flask-Limiter
        # em produção. Se REDIS_URL estiver definido, usa Redis; senão, in-memory explícito.
        import os as _os
        _redis_url = _os.environ.get("REDIS_URL", "").strip()
        _storage_uri = _redis_url if _redis_url else "memory://"
        _limiter = Limiter(app=app, key_func=get_remote_address, default_limits=[], storage_uri=_storage_uri)
    except Exception:
        _limiter = None

def _rate_limit(limit_str: str):
    def decorator(f):
        if _limiter:
            return _limiter.limit(limit_str)(f)
        return f
    return decorator

def _validar_email(email: str) -> bool:
    """FIX ERRO-009: Valida formato de e-mail com regex."""
    import re as _re
    return bool(_re.match(r'^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$', email))


def _url_next_segura(next_url: str | None) -> str:
    """FIX SEC-005: Valida que o parâmetro 'next' é uma URL relativa ao mesmo host.
    Previne Open Redirect (ex.: next=//evil.com ou next=https://phishing.site).
    Retorna a URL apenas se for segura (relativa e sem esquema externo).
    """
    if not next_url:
        return url_for("dashboard.dashboard")
    parsed = urlparse(next_url)
    # Rejeita qualquer URL com esquema (http/https) ou netloc (//evil.com)
    if parsed.scheme or parsed.netloc:
        return url_for("dashboard.dashboard")
    return next_url


# FIX ERRO-005: Validação de senha robusta (maiúscula, minúscula, número, especial)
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
    # FIX (2026-03-06): regex anterior gerava SyntaxError por conter aspas simples dentro de string com aspas simples
    # Aceita qualquer caractere que NÃO seja letra ou número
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
        # FIX ERRO-009: validar formato de e-mail antes de consultar o banco
        if not _validar_email(email):
            flash("E-mail ou senha incorretos.", "danger")
            return redirect(url_for("auth.login"))
        with get_db_connection() as conn:
            u = conn.execute("SELECT * FROM usuarios WHERE LOWER(email)=?", (email,)).fetchone()
            if not u or not check_password_hash(u["senha"], senha):
                flash("E-mail ou senha incorretos.", "danger")
                return redirect(url_for("auth.login"))
            # BUG-A01 FIX v34: bloquear login de contas desativadas pelo admin
            if int(u["ativo"] if u["ativo"] is not None else 1) == 0:
                flash("Sua conta está desativada. Entre em contato com o administrador.", "danger")
                return redirect(url_for("auth.login"))
            # Verificar 2FA
            fa = conn.execute("SELECT * FROM usuario_2fa WHERE usuario_id=? AND ativo=1", (u["id"],)).fetchone()
            if fa:
                session["2fa_uid"] = u["id"]
                return redirect(url_for("auth.login_2fa"))
            user = User(u["id"], u["nome"], u["email"],
                        is_admin=bool(int(u["is_admin"] if u["is_admin"] is not None else 0)),
                        ativo=True)
            login_user(user, remember=bool(request.form.get("lembrar")))
            registrar_auditoria(conn, u["id"], "login", request=request)
            conn.commit()
        return redirect(_url_next_segura(request.args.get("next")))
    return render_template("login.html")


# ── 2FA ───────────────────────────────────────────────────────────────────
@bp.route("/login/2fa", methods=["GET", "POST"])
def login_2fa():
    uid = session.get("2fa_uid")
    if not uid:
        return redirect(url_for("auth.login"))
    if request.method == "POST":
        codigo = (request.form.get("codigo") or "").strip()
        with get_db_connection() as conn:
            fa = conn.execute("SELECT secret FROM usuario_2fa WHERE usuario_id=? AND ativo=1", (uid,)).fetchone()
            if not fa or not pyotp.TOTP(fa["secret"]).verify(codigo, valid_window=1):
                flash("Código inválido ou expirado.", "danger")
                return redirect(url_for("auth.login_2fa"))
            u = conn.execute("SELECT * FROM usuarios WHERE id=?", (uid,)).fetchone()
            # BUG-A01 FIX v34: bloquear 2FA de contas desativadas
            if int(u["ativo"] if u["ativo"] is not None else 1) == 0:
                flash("Sua conta está desativada. Entre em contato com o administrador.", "danger")
                session.pop("2fa_uid", None)
                return redirect(url_for("auth.login"))
            user = User(u["id"], u["nome"], u["email"],
                        is_admin=bool(int(u["is_admin"] if u["is_admin"] is not None else 0)),
                        ativo=True)
            login_user(user)
            registrar_auditoria(conn, uid, "login_2fa", request=request)
            conn.commit()
        session.pop("2fa_uid", None)
        return redirect(url_for("dashboard.dashboard"))
    return render_template("login_2fa.html")


# ── Registro ──────────────────────────────────────────────────────────────
@bp.route("/registrar", methods=["GET", "POST"])
@_rate_limit("5 per minute")
def registrar():
    from settings import INVITE_CODE, REGISTRO_ABERTO

    # BUG-S01 FIX v32: Verificação de registro aberto / código de convite
    # Se REGISTRO_ABERTO=false e não há INVITE_CODE, bloqueia qualquer cadastro
    if not REGISTRO_ABERTO and not INVITE_CODE:
        flash("O cadastro de novos usuários está desabilitado. Entre em contato com o administrador.", "warning")
        return redirect(url_for("auth.login"))

    if request.method == "POST":
        nome  = (request.form.get("nome")  or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        senha = request.form.get("senha") or ""

        # FIX ERRO-009: validar formato de e-mail
        if not _validar_email(email):
            flash("E-mail inválido. Verifique o endereço informado.", "warning")
            return redirect(url_for("auth.registrar"))

        # BUG-S01 FIX v32: Validar código de convite quando INVITE_CODE está definido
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
            # BUG-A01 FIX v34: primeiro usuário cadastrado recebe is_admin=1 automaticamente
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


# ── Logout ────────────────────────────────────────────────────────────────
@bp.route("/alterar-senha", methods=["GET", "POST"])
@login_required
def alterar_senha():
    """SENHA-002 v44: permite ao usuário logado trocar sua própria senha."""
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
                # FIX MAINT-001: remove tokens expirados ou já usados para não acumular lixo no banco
                conn.execute(
                    "DELETE FROM senha_tokens WHERE usado = 1 OR expira_em <= datetime('now')"
                )
                conn.commit()
                _enviar_email_recuperacao(email, token)
        flash("Se o e-mail estiver cadastrado, você receberá um link de recuperação em breve.", "info")
        return redirect(url_for("auth.login"))
    return render_template("recuperar_senha.html")


@bp.route("/redefinir-senha/<token>", methods=["GET", "POST"])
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
    """
    BUG-S02 FIX v32:
    - Adicionado suporte a SSL direto (SMTP_USE_SSL=true, porta 465)
    - Erros de SMTP agora são logados em vez de descartados silenciosamente
    - Verificação prévia de configuração com mensagem de erro clara no log
    """
    from settings import SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS, SMTP_FROM, APP_BASE_URL, SMTP_USE_SSL
    if not SMTP_HOST or not SMTP_USER:
        logger.error(
            "[SMTP] Recuperação de senha: SMTP_HOST ou SMTP_USER não configurados. "
            "Defina as variáveis SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASS e SMTP_FROM "
            "nas variáveis de ambiente do Railway (ou .env local)."
        )
        return
    try:
        base = (APP_BASE_URL or "").rstrip("/")
        link = f"{base}/redefinir-senha/{token}"
        msg = MIMEText(
            f"Clique no link para redefinir sua senha:\n\n{link}\n\n"
            f"O link expira em 1 hora. Se não solicitou, ignore este e-mail.",
            "plain", "utf-8"
        )
        msg["Subject"] = "FinançasPro — Recuperação de senha"
        msg["From"]    = SMTP_FROM
        msg["To"]      = email

        if SMTP_USE_SSL:
            # SSL direto (porta 465)
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=context) as s:
                s.login(SMTP_USER, SMTP_PASS)
                s.sendmail(SMTP_FROM, [email], msg.as_string())
        else:
            # STARTTLS (porta 587 — padrão Gmail/Outlook)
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
            "Verifique SMTP_USER e SMTP_PASS. Para Gmail, use uma Senha de App "
            "(https://myaccount.google.com/apppasswords).", email
        )
    except smtplib.SMTPConnectError:
        logger.error(
            "[SMTP] Não foi possível conectar ao servidor %s:%s. "
            "Verifique SMTP_HOST e SMTP_PORT. Para SSL direto, defina SMTP_USE_SSL=true e SMTP_PORT=465.",
            SMTP_HOST, SMTP_PORT
        )
    except Exception as exc:
        # FIX ERRO-007: Não logar o exc completo no nível error (pode conter info sensível)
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

        # Gerar novo secret para exibir QR
        u = conn.execute("SELECT email FROM usuarios WHERE id=?", (uid,)).fetchone()
        secret = fa["secret"] if fa else pyotp.random_base32()
        totp = pyotp.TOTP(secret)
        uri = totp.provisioning_uri(name=u["email"], issuer_name="FinançasPro")
        # Gerar QR code em base64
        qr_img = qrcode.make(uri)
        buf = io.BytesIO()
        qr_img.save(buf, format="PNG")
        qr_b64 = base64.b64encode(buf.getvalue()).decode()
        fa_ativo = bool(fa and fa["ativo"])
    return render_template("configurar_2fa.html",
                           secret=secret, qr_b64=qr_b64,
                           fa_ativo=fa_ativo)
