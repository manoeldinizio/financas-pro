"""
blueprints/admin.py  —  FinançasPro v35
Painel de administração completo:
  - Gerenciamento de usuários
  - Status das APIs (IA, Telegram, email)
  - Configurações do sistema (variáveis de ambiente)
  - Estatísticas globais
  - Configuração do bot Telegram

Acesso restrito a usuários com is_admin = 1.
"""
from __future__ import annotations

import logging
import os
from functools import wraps

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for, abort
from flask_login import current_user, login_required

from database import get_db_connection

bp = Blueprint("admin", __name__, url_prefix="/admin")
logger = logging.getLogger(__name__)


# ── Decorator de proteção admin ───────────────────────────────────────────
def admin_required(f):
    """Exige que o usuário logado tenha is_admin = 1."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))
        with get_db_connection() as conn:
            row = conn.execute(
                "SELECT is_admin FROM usuarios WHERE id = ?", (int(current_user.id),)
            ).fetchone()
        if not row or not int(row["is_admin"] or 0):
            abort(403)
        return f(*args, **kwargs)
    return decorated


def _status_chaves() -> dict:
    """Retorna status das chaves de API sem expor os valores."""
    return {
        "gemini":    bool(os.getenv("GEMINI_API_KEY", "").strip()),
        "openai":    bool(os.getenv("OPENAI_API_KEY", "").strip()),
        "anthropic": bool(os.getenv("ANTHROPIC_API_KEY", "").strip()),
        "telegram":  bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip()),
        "smtp":      bool(os.getenv("SMTP_HOST", "").strip()),
        "brapi":     bool(os.getenv("BRAPI_TOKEN", "").strip()),
        "gdrive":    bool(os.getenv("GDRIVE_CREDENTIALS_JSON", "").strip()),
        "pluggy":    bool(os.getenv("PLUGGY_CLIENT_ID", "").strip()),
    }


def _vars_sistema() -> dict:
    """Retorna variáveis de sistema não sensíveis para exibição."""
    return {
        "APP_BASE_URL":         os.getenv("APP_BASE_URL", "—"),
        "GEMINI_MODEL":         os.getenv("GEMINI_MODEL", "gemini-2.0-flash (padrão)"),
        "OPENAI_MODEL":         os.getenv("OPENAI_MODEL", "gpt-4o-mini (padrão)"),
        "CLAUDE_MODEL":         os.getenv("CLAUDE_MODEL", "claude-3-haiku-20240307 (padrão)"),
        "MAX_UPLOAD_MB":        os.getenv("MAX_UPLOAD_MB", "8"),
        "REGISTRO_ABERTO":      os.getenv("REGISTRO_ABERTO", "true"),
        "INVITE_CODE":          "***" if os.getenv("INVITE_CODE", "") else "(não definido)",
        "MOEDA_PADRAO":         os.getenv("MOEDA_PADRAO", "BRL"),
        "CACHE_TYPE":           os.getenv("CACHE_TYPE", "SimpleCache"),
        "RUN_SCHEDULER":        os.getenv("RUN_SCHEDULER", "0"),
        "PRODUCTION":           os.getenv("PRODUCTION", "—"),
        "FLASK_ENV":            os.getenv("FLASK_ENV", "—"),
    }


# ── Painel principal ──────────────────────────────────────────────────────
@bp.route("/")
@login_required
@admin_required
def index():
    with get_db_connection() as conn:
        usuarios = conn.execute(
            """
            SELECT u.id, u.nome, u.email, u.is_admin, u.ativo,
                   MAX(a.criado_em) AS ultimo_acesso,
                   COUNT(DISTINCT l.id) AS total_lancamentos
            FROM usuarios u
            LEFT JOIN audit_log a ON a.usuario_id = u.id AND a.acao IN ('login','login_2fa')
            LEFT JOIN lancamentos l ON l.usuario_id = u.id
            GROUP BY u.id
            ORDER BY u.id
            """
        ).fetchall()
        usuarios = [dict(u) for u in usuarios]

        # Estatísticas globais
        stats = {}
        try:
            stats["total_lancamentos"] = conn.execute("SELECT COUNT(*) AS c FROM lancamentos").fetchone()["c"]
            stats["total_contas"]     = conn.execute("SELECT COUNT(*) AS c FROM contas").fetchone()["c"]
            stats["total_cartoes"]    = conn.execute("SELECT COUNT(*) AS c FROM cartoes").fetchone()["c"]
            stats["total_metas"]      = conn.execute("SELECT COUNT(*) AS c FROM metas WHERE ativa=1").fetchone()["c"]
            stats["total_telegram"]   = conn.execute("SELECT COUNT(*) AS c FROM telegram_usuarios WHERE ativo=1").fetchone()["c"]
            # Auditoria recente
            audit_recente = conn.execute(
                "SELECT a.acao, a.criado_em, a.ip, u.nome FROM audit_log a "
                "LEFT JOIN usuarios u ON u.id = a.usuario_id "
                "ORDER BY a.criado_em DESC LIMIT 20"
            ).fetchall()
            stats["audit_recente"] = [dict(r) for r in audit_recente]
        except Exception:
            stats["audit_recente"] = []

    chaves = _status_chaves()
    vars_sis = _vars_sistema()

    return render_template(
        "admin.html",
        usuarios=usuarios,
        stats=stats,
        chaves=chaves,
        vars_sis=vars_sis,
    )


# ── Ativar / Desativar conta ──────────────────────────────────────────────
@bp.route("/usuario/<int:uid>/toggle_ativo", methods=["POST"])
@login_required
@admin_required
def toggle_ativo(uid: int):
    if uid == int(current_user.id):
        flash("Você não pode desativar sua própria conta.", "warning")
        return redirect(url_for("admin.index"))

    with get_db_connection() as conn:
        row = conn.execute("SELECT ativo, nome FROM usuarios WHERE id = ?", (uid,)).fetchone()
        if not row:
            flash("Usuário não encontrado.", "danger")
            return redirect(url_for("admin.index"))

        novo_ativo = 0 if int(row["ativo"] or 1) else 1
        conn.execute("UPDATE usuarios SET ativo = ? WHERE id = ?", (novo_ativo, uid))
        conn.commit()
        acao = "ativada" if novo_ativo else "desativada"
        logger.info("[ADMIN] Conta %s (id=%d) %s por admin id=%s", row["nome"], uid, acao, current_user.id)
        flash(f"Conta de '{row['nome']}' {acao} com sucesso.", "success")

    return redirect(url_for("admin.index"))


# ── Promover / Rebaixar admin ─────────────────────────────────────────────
@bp.route("/usuario/<int:uid>/toggle_admin", methods=["POST"])
@login_required
@admin_required
def toggle_admin(uid: int):
    if uid == int(current_user.id):
        flash("Você não pode alterar seu próprio nível admin.", "warning")
        return redirect(url_for("admin.index"))

    with get_db_connection() as conn:
        row = conn.execute("SELECT is_admin, nome FROM usuarios WHERE id = ?", (uid,)).fetchone()
        if not row:
            flash("Usuário não encontrado.", "danger")
            return redirect(url_for("admin.index"))

        novo_admin = 0 if int(row["is_admin"] or 0) else 1
        conn.execute("UPDATE usuarios SET is_admin = ? WHERE id = ?", (novo_admin, uid))
        conn.commit()
        acao = "promovido a admin" if novo_admin else "rebaixado de admin"
        logger.info("[ADMIN] Usuário %s (id=%d) %s por admin id=%s", row["nome"], uid, acao, current_user.id)
        flash(f"'{row['nome']}' {acao} com sucesso.", "success")

    return redirect(url_for("admin.index"))


# ── Forçar logout ──────────────────────────────────────────────────────────
@bp.route("/usuario/<int:uid>/revogar_sessao", methods=["POST"])
@login_required
@admin_required
def revogar_sessao(uid: int):
    if uid == int(current_user.id):
        flash("Use o logout normal para encerrar sua própria sessão.", "warning")
        return redirect(url_for("admin.index"))

    with get_db_connection() as conn:
        row = conn.execute("SELECT nome FROM usuarios WHERE id = ?", (uid,)).fetchone()
        if not row:
            flash("Usuário não encontrado.", "danger")
            return redirect(url_for("admin.index"))

        conn.execute(
            "INSERT INTO audit_log (usuario_id, acao, detalhes, ip) VALUES (?, 'admin_sessao_revogada', ?, ?)",
            (uid, f"Revogado pelo admin id={current_user.id}", request.remote_addr),
        )
        conn.commit()
        flash(f"Revogação de sessão de '{row['nome']}' registrada no audit_log.", "info")

    return redirect(url_for("admin.index"))


# ── Registrar webhook Telegram (acesso admin) ─────────────────────────────
@bp.route("/telegram/registrar-webhook", methods=["POST"])
@login_required
@admin_required
def admin_registrar_webhook():
    """Registra o webhook do Telegram (acesso exclusivo de admin)."""
    from blueprints.telegram_bot import registrar_webhook
    result = registrar_webhook()
    if result.get("ok"):
        flash("✅ Webhook do Telegram registrado com sucesso!", "success")
    else:
        flash(f"❌ Falha ao registrar webhook: {result.get('description', result)}", "danger")
    return redirect(url_for("admin.index"))


# ── API: status das chaves (JSON) ─────────────────────────────────────────
@bp.route("/api/status-chaves")
@login_required
@admin_required
def api_status_chaves():
    return jsonify(_status_chaves())


# ── Resetar modelo Gemini de todos os usuários ─────────────────────────────
@bp.route("/acoes/resetar-gemini", methods=["POST"])
@login_required
@admin_required
def resetar_gemini():
    """Força todos os usuários com gemini-1.5-flash para gemini-2.0-flash."""
    with get_db_connection() as conn:
        r = conn.execute(
            "UPDATE configuracoes SET ai_model = 'gemini-2.0-flash' "
            "WHERE ai_provider = 'gemini' AND ai_model IN "
            "('gemini-1.5-flash', 'gemini-1.5-flash-latest', 'gemini-1.5-pro', 'gemini-pro')"
        )
        conn.commit()
        qtd = r.rowcount
    flash(f"✅ {qtd} configuração(ões) de modelo Gemini atualizadas para gemini-2.0-flash.", "success")
    return redirect(url_for("admin.index"))
