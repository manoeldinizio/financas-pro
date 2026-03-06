"""
blueprints/admin.py  —  FinançasPro v34
Painel de administração: listagem, ativação/desativação e promoção de usuários.

Acesso restrito a usuários com is_admin = 1.
O primeiro usuário cadastrado recebe is_admin = 1 automaticamente (ver auth.py).
"""
from __future__ import annotations

import logging
from functools import wraps

from flask import Blueprint, flash, redirect, render_template, request, url_for, abort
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
    return render_template("admin.html", usuarios=usuarios)


# ── Ativar / Desativar conta ──────────────────────────────────────────────
@bp.route("/usuario/<int:uid>/toggle_ativo", methods=["POST"])
@login_required
@admin_required
def toggle_ativo(uid: int):
    """Ativa ou desativa a conta de um usuário (exceto o próprio admin)."""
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
    """Promove ou remove o nível admin de um usuário (exceto si mesmo)."""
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


# ── Forçar logout (revogar sessão) ────────────────────────────────────────
@bp.route("/usuario/<int:uid>/revogar_sessao", methods=["POST"])
@login_required
@admin_required
def revogar_sessao(uid: int):
    """
    Registra revogação de sessão no audit_log.
    (O Flask-Login usa cookies do lado do cliente; para invalidação real,
     seria necessário um store de sessão server-side como Redis.)
    """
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
