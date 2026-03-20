from __future__ import annotations

import logging
_log = logging.getLogger(__name__)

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


@bp.route("/api/notificacoes")
@login_required
def api_notificacoes():
    uid = int(current_user.id)
    try:
        limit = max(1, min(50, int(request.args.get("limit", 10))))
    except (ValueError, TypeError):
        _log.warning('[notificacoes] Erro silencioso em: limit = max(1, min(50, int(request.args.get(limit,')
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
        # FIX UX-001: Devolve o saldo atualizado de não lidas para atualizar o 'badge' do sininho na hora
        restantes = conn.execute("SELECT COUNT(*) AS c FROM notificacoes WHERE usuario_id=? AND lida=0", (uid,)).fetchone()["c"]
    return jsonify({"ok": True, "total_nao_lidas": restantes})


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
    return jsonify({"ok": True, "total_nao_lidas": 0})


@bp.route("/api/notificacoes/limpar", methods=["POST"])
@login_required
def limpar():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        # Apaga apenas as que já foram lidas para não sumir com avisos importantes não vistos
        conn.execute(
            "DELETE FROM notificacoes WHERE usuario_id=? AND lida=1",
            (uid,)
        )
        conn.commit()
        restantes = conn.execute("SELECT COUNT(*) AS c FROM notificacoes WHERE usuario_id=? AND lida=0", (uid,)).fetchone()["c"]
    return jsonify({"ok": True, "total_nao_lidas": restantes})


# Rota mantida por compatibilidade com código legado
@bp.route("/api/notificacoes/marcar-lida", methods=["POST"])
@login_required
def marcar_lida():
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    nid = data.get("id")
    with get_db_connection() as conn:
        if nid:
            conn.execute("UPDATE notificacoes SET lida=1 WHERE id=? AND usuario_id=?", (nid, uid))
        else:
            conn.execute("UPDATE notificacoes SET lida=1 WHERE usuario_id=?", (uid,))
        conn.commit()
    return jsonify({"ok": True})