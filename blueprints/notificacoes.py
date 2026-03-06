from __future__ import annotations

from flask import Blueprint, jsonify, render_template, request
from flask_login import current_user, login_required
from database import get_db_connection

bp = Blueprint("notificacoes", __name__)


@bp.route("/notificacoes")
@login_required
def notificacoes():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        items = [dict(r) for r in conn.execute(
            """SELECT * FROM notificacoes WHERE usuario_id=?
               ORDER BY criado_em DESC LIMIT 50""",
            (uid,)
        ).fetchall()]
    return render_template("notificacoes.html", notificacoes=items)


# ── FIX: endpoint principal que o base.html consome via JS ─────────────────
# GET /api/notificacoes?limit=N  →  {notificacoes: [...], total_nao_lidas: N}
@bp.route("/api/notificacoes")
@login_required
def api_notificacoes():
    uid = int(current_user.id)
    try:
        limit = max(1, min(50, int(request.args.get("limit", 10))))
    except (ValueError, TypeError):
        limit = 10

    with get_db_connection() as conn:
        total_nao_lidas = conn.execute(
            "SELECT COUNT(*) AS c FROM notificacoes WHERE usuario_id=? AND lida=0",
            (uid,)
        ).fetchone()["c"]

        rows = [dict(r) for r in conn.execute(
            """SELECT id, tipo, titulo, mensagem, url, lida,
                      strftime('%d/%m/%Y %H:%M', criado_em) AS criado_em
               FROM notificacoes WHERE usuario_id=?
               ORDER BY criado_em DESC LIMIT ?""",
            (uid, limit)
        ).fetchall()]

    return jsonify({"notificacoes": rows, "total_nao_lidas": total_nao_lidas})


# ── FIX: marcar notificação individual como lida ───────────────────────────
# POST /api/notificacoes/<id>/ler
@bp.route("/api/notificacoes/<int:nid>/ler", methods=["POST"])
@login_required
def api_marcar_lida(nid: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        conn.execute(
            "UPDATE notificacoes SET lida=1 WHERE id=? AND usuario_id=?",
            (nid, uid)
        )
        conn.commit()
    return jsonify({"ok": True})


# ── FIX: marcar TODAS as notificações como lidas ───────────────────────────
# POST /api/notificacoes/marcar-todas
@bp.route("/api/notificacoes/marcar-todas", methods=["POST"])
@login_required
def api_marcar_todas():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        conn.execute(
            "UPDATE notificacoes SET lida=1 WHERE usuario_id=?",
            (uid,)
        )
        conn.commit()
    return jsonify({"ok": True})


# ── mantidos por compatibilidade com código legado ─────────────────────────
@bp.route("/api/notificacoes/nao-lidas")
@login_required
def api_nao_lidas():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        count = conn.execute(
            "SELECT COUNT(*) AS c FROM notificacoes WHERE usuario_id=? AND lida=0",
            (uid,)
        ).fetchone()["c"]
        recentes = [dict(r) for r in conn.execute(
            """SELECT id, tipo, titulo, mensagem, url, criado_em
               FROM notificacoes WHERE usuario_id=? AND lida=0
               ORDER BY criado_em DESC LIMIT 5""",
            (uid,)
        ).fetchall()]
    return jsonify({"count": count, "recentes": recentes})


@bp.route("/api/notificacoes/marcar-lida", methods=["POST"])
@login_required
def marcar_lida():
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    nid = data.get("id")
    with get_db_connection() as conn:
        if nid:
            conn.execute(
                "UPDATE notificacoes SET lida=1 WHERE id=? AND usuario_id=?",
                (nid, uid)
            )
        else:
            conn.execute(
                "UPDATE notificacoes SET lida=1 WHERE usuario_id=?",
                (uid,)
            )
        conn.commit()
    return jsonify({"ok": True})


@bp.route("/api/notificacoes/limpar", methods=["POST"])
@login_required
def limpar():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        conn.execute(
            "DELETE FROM notificacoes WHERE usuario_id=? AND lida=1",
            (uid,)
        )
        conn.commit()
    return jsonify({"ok": True})
