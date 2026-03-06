"""
blueprints/admin.py  —  FinançasPro v38
Painel de administração completo:
  - Gerenciamento de usuários
  - Status das APIs (IA, Telegram, email)
  - Configurações do sistema (variáveis de ambiente)
  - Estatísticas globais
  - Configuração do bot Telegram
  - Visualizador e download de logs do sistema (FIX LOG-001 v38)

Acesso restrito a usuários com is_admin = 1.
"""
from __future__ import annotations

import logging
import os
from functools import wraps

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for, abort, send_file, Response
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
        "CLAUDE_MODEL":         os.getenv("CLAUDE_MODEL", "claude-haiku-4-5-20251001 (padrão)"),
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
        logs_url=url_for("admin.logs"),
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


# ─────────────────────────────────────────────────────────────────────────────
# FIX LOG-001 v38 — Visualizador de logs do sistema
# ─────────────────────────────────────────────────────────────────────────────

@bp.route("/logs")
@login_required
@admin_required
def logs():
    """Exibe as últimas linhas do log do sistema em tempo real."""
    from blueprints.app_logger import listar_arquivos_log, ler_ultimas_linhas, get_log_path

    nivel_filtro = (request.args.get("nivel") or "ALL").upper()
    n_linhas = max(50, min(2000, int(request.args.get("n", 500))))

    linhas = ler_ultimas_linhas(n=n_linhas, nivel_filtro=nivel_filtro if nivel_filtro != "ALL" else None)
    arquivos = listar_arquivos_log()
    log_path = get_log_path()

    # Estatísticas rápidas das linhas carregadas
    stats_nivel = {"ERROR": 0, "WARNING": 0, "INFO": 0, "DEBUG": 0}
    for linha in linhas:
        for lvl in stats_nivel:
            if f"| {lvl}" in linha:
                stats_nivel[lvl] += 1
                break

    return render_template(
        "admin_logs.html",
        linhas=linhas,
        arquivos=arquivos,
        log_path=log_path,
        nivel_filtro=nivel_filtro,
        n_linhas=n_linhas,
        stats_nivel=stats_nivel,
        total_linhas=len(linhas),
    )


@bp.route("/logs/download")
@login_required
@admin_required
def logs_download():
    """Download do arquivo de log atual."""
    from blueprints.app_logger import get_log_path
    import os

    log_path = get_log_path()
    if not os.path.exists(log_path):
        flash("Arquivo de log não encontrado.", "warning")
        return redirect(url_for("admin.logs"))

    return send_file(
        log_path,
        as_attachment=True,
        download_name="financas_pro_sistema.log",
        mimetype="text/plain; charset=utf-8",
    )


@bp.route("/logs/download/<nome_arquivo>")
@login_required
@admin_required
def logs_download_arquivo(nome_arquivo: str):
    """Download de um arquivo de log rotacionado específico."""
    from blueprints.app_logger import get_log_dir
    import os

    # Sanitiza o nome do arquivo (só permite nomes simples, sem /)
    nome_seguro = os.path.basename(nome_arquivo)
    if ".." in nome_seguro or "/" in nome_seguro or "\\" in nome_seguro:
        abort(400)
    if not nome_seguro.startswith("financas.log"):
        abort(400)

    log_dir = get_log_dir()
    path = os.path.join(log_dir, nome_seguro)
    if not os.path.exists(path):
        flash("Arquivo não encontrado.", "warning")
        return redirect(url_for("admin.logs"))

    return send_file(
        path,
        as_attachment=True,
        download_name=nome_seguro,
        mimetype="text/plain; charset=utf-8",
    )


@bp.route("/logs/api")
@login_required
@admin_required
def logs_api():
    """API JSON para polling de novas linhas (usado pelo frontend para auto-refresh)."""
    from blueprints.app_logger import ler_ultimas_linhas

    nivel = (request.args.get("nivel") or "ALL").upper()
    n = max(10, min(500, int(request.args.get("n", 100))))
    linhas = ler_ultimas_linhas(n=n, nivel_filtro=nivel if nivel != "ALL" else None)
    return jsonify({"linhas": linhas, "total": len(linhas)})

