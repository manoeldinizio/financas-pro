"""
blueprints/admin.py  —  FinançasPro v36-final
Painel de administração completo:
  - Gerenciamento de usuários
  - Status das APIs (IA, Telegram, email)
  - Configurações do sistema (variáveis de ambiente)
  - Estatísticas globais
  - Configuração do bot Telegram
  - Visualizador e download de logs do sistema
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


def admin_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if not current_user.is_authenticated:
            return redirect(url_for("auth.login"))
        # BUG-023 FIX: usa is_admin do objeto de sessão (carregado no login).
        # Fallback ao banco apenas se o atributo não estiver disponível.
        is_admin_val = getattr(current_user, "is_admin", None)
        if is_admin_val is None:
            with get_db_connection() as conn:
                row = conn.execute(
                    "SELECT is_admin FROM usuarios WHERE id = ?", (int(current_user.id),)
                ).fetchone()
            is_admin_val = int(row["is_admin"] or 0) if row else 0
        if not int(is_admin_val or 0):
            abort(403)
        return f(*args, **kwargs)
    return decorated


def _status_chaves() -> dict:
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
    return {
        "APP_BASE_URL":         os.getenv("APP_BASE_URL", "—"),
        "GEMINI_MODEL":         os.getenv("GEMINI_MODEL", "gemini-2.5-flash-lite (padrão)"),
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


@bp.route("/")
@login_required
@admin_required
def index():
    with get_db_connection() as conn:
        # BUGFIX de Performance: Subqueries resolvem lentidão massiva do LEFT JOIN
        usuarios = conn.execute(
            """
            SELECT u.id, u.nome, u.email, u.is_admin, u.ativo,
                   (SELECT MAX(criado_em) FROM audit_log WHERE usuario_id = u.id AND acao IN ('login','login_2fa')) AS ultimo_acesso,
                   (SELECT COUNT(id) FROM lancamentos WHERE usuario_id = u.id) AS total_lancamentos
            FROM usuarios u
            ORDER BY u.id
            """
        ).fetchall()
        usuarios = [dict(u) for u in usuarios]

        # Estatísticas globais
        stats = {}
        try:
            stats["total_lancamentos"] = conn.execute("SELECT COUNT(id) AS c FROM lancamentos").fetchone()["c"]
            stats["total_contas"]     = conn.execute("SELECT COUNT(id) AS c FROM contas").fetchone()["c"]
            stats["total_cartoes"]    = conn.execute("SELECT COUNT(id) AS c FROM cartoes").fetchone()["c"]
            stats["total_metas"]      = conn.execute("SELECT COUNT(id) AS c FROM metas WHERE ativa=1").fetchone()["c"]
            stats["total_telegram"]   = conn.execute("SELECT COUNT(id) AS c FROM telegram_usuarios WHERE ativo=1").fetchone()["c"]
            
            # NOVIDADE: Monitorização do peso da Base de Dados no Disco
            from database import DB_PATH
            if os.path.exists(DB_PATH):
                stats["db_size_mb"] = round(os.path.getsize(DB_PATH) / (1024 * 1024), 2)
            else:
                stats["db_size_mb"] = 0.0

            # Auditoria recente
            audit_recente = conn.execute(
                "SELECT a.acao, a.criado_em, a.ip, u.nome FROM audit_log a "
                "LEFT JOIN usuarios u ON u.id = a.usuario_id "
                "ORDER BY a.id DESC LIMIT 20"
            ).fetchall()
            stats["audit_recente"] = [dict(r) for r in audit_recente]
        except Exception as e:
            stats["audit_recente"] = []
            stats["db_size_mb"] = 0.0
            logger.error("[Admin] Erro ao compilar estatísticas: %s", e)

    chaves = _status_chaves()
    vars_sis = _vars_sistema()

    return render_template(
        "admin.html",
        usuarios=usuarios,
        stats=stats,
        chaves=chaves,
        vars_sis=vars_sis,
        logs_url=url_for("admin.logs"),
        download_db_url=url_for("admin.download_db"),
    )


@bp.route("/usuario/<int:uid>/toggle_ativo", methods=["POST"])
@login_required
@admin_required
def toggle_ativo(uid: int):
    if uid == int(current_user.id):
        flash("Você não pode desativar a sua própria conta.", "warning")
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


@bp.route("/usuario/<int:uid>/toggle_admin", methods=["POST"])
@login_required
@admin_required
def toggle_admin(uid: int):
    if uid == int(current_user.id):
        flash("Você não pode alterar o seu próprio nível admin.", "warning")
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


@bp.route("/usuario/<int:uid>/revogar_sessao", methods=["POST"])
@login_required
@admin_required
def revogar_sessao(uid: int):
    if uid == int(current_user.id):
        flash("Use o logout normal para encerrar a sua própria sessão.", "warning")
        return redirect(url_for("admin.index"))

    with get_db_connection() as conn:
        row = conn.execute("SELECT nome FROM usuarios WHERE id = ?", (uid,)).fetchone()
        if not row:
            flash("Usuário não encontrado.", "danger")
            return redirect(url_for("admin.index"))

        conn.execute(
            "INSERT INTO audit_log (usuario_id, acao, detalhes, ip) VALUES (?, 'admin_sessao_revogada', ?, ?)",
            (uid, f"Revogação exigida pelo admin id={current_user.id}", request.remote_addr),
        )
        conn.commit()
        flash(f"Aviso registrado para '{row['nome']}'. Para expulsar imediatamente, use o botão 'Desativar Conta'.", "info")

    return redirect(url_for("admin.index"))


@bp.route("/banco-de-dados/download", methods=["GET"])
@login_required
@admin_required
def download_db():
    """Permite ao administrador exportar a base de dados SQLite completa."""
    from database import DB_PATH
    
    if not os.path.exists(DB_PATH):
        flash("Arquivo de banco de dados não encontrado.", "danger")
        return redirect(url_for("admin.index"))
        
    logger.warning("[ADMIN] Download completo do banco de dados iniciado pelo admin id=%s", current_user.id)
    return send_file(
        DB_PATH,
        as_attachment=True,
        download_name="financas_pro_backup_manual.db",
        mimetype="application/x-sqlite3"
    )


@bp.route("/telegram/registrar-webhook", methods=["POST"])
@login_required
@admin_required
def admin_registrar_webhook():
    from blueprints.telegram_bot import registrar_webhook
    result = registrar_webhook()
    
    if result.get("ok"):
        flash("✅ Webhook do Telegram registrado com sucesso!", "success")
    else:
        flash(f"❌ Falha ao registrar webhook: {result.get('description', result)}", "danger")
        
    return redirect(url_for("admin.index"))


@bp.route("/api/status-chaves")
@login_required
@admin_required
def api_status_chaves():
    return jsonify(_status_chaves())


@bp.route("/acoes/resetar-gemini", methods=["POST"])
@login_required
@admin_required
def resetar_gemini():
    """Força todos os usuários com modelo gemini obsoleto para gemini-2.5-flash-lite."""
    with get_db_connection() as conn:
        r = conn.execute(
            "UPDATE configuracoes SET ai_model = 'gemini-2.5-flash-lite' "
            "WHERE ai_provider = 'gemini' AND ai_model IN "
            "('gemini-1.5-flash', 'gemini-1.5-flash-latest', 'gemini-1.5-pro', 'gemini-pro', "
            "'gemini-2.0-flash-lite', 'gemini-2.0-flash-lite-001', 'gemini-2.0-flash', "
            "'gemini-3.1-flash-lite-preview', 'gemini-3.1-flash-lite', 'gemini-2.5-flash-lite-preview-04-17')"
        )
        conn.commit()
        qtd = r.rowcount
        
    flash(f"✅ {qtd} configuração(ões) de modelo Gemini atualizadas para gemini-2.5-flash-lite.", "success")
    return redirect(url_for("admin.index"))


@bp.route("/logs")
@login_required
@admin_required
def logs():
    from blueprints.app_logger import listar_arquivos_log, ler_ultimas_linhas, get_log_path

    nivel_filtro = (request.args.get("nivel") or "ALL").upper()
    n_linhas = max(50, min(2000, int(request.args.get("n", 500))))

    linhas = ler_ultimas_linhas(n=n_linhas, nivel_filtro=nivel_filtro if nivel_filtro != "ALL" else None)
    arquivos = listar_arquivos_log()
    log_path = get_log_path()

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
    from blueprints.app_logger import get_log_dir
    import os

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
    from blueprints.app_logger import ler_ultimas_linhas

    nivel = (request.args.get("nivel") or "ALL").upper()
    n = max(10, min(500, int(request.args.get("n", 100))))
    linhas = ler_ultimas_linhas(n=n, nivel_filtro=nivel if nivel != "ALL" else None)
    
    return jsonify({"linhas": linhas, "total": len(linhas)})