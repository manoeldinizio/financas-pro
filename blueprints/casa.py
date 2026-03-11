from __future__ import annotations

import logging
_log = logging.getLogger(__name__)

import uuid

from flask import Blueprint, flash, redirect, request, session, url_for
from flask_login import current_user, login_required
from urllib.parse import urlparse

from database import get_db_connection
from common import _get_user_casa_id, _gerar_codigo_casa


def _safe_referrer() -> str:
    """Retorna o referrer somente se for da mesma origem, evitando open redirect."""
    ref = request.referrer or ""
    if ref:
        parsed = urlparse(ref)
        host = urlparse(request.host_url).netloc
        if parsed.netloc == host or not parsed.netloc:
            return ref
    return url_for("dashboard.dashboard")

bp = Blueprint("casa", __name__)


@bp.route("/toggle_modo_casa", methods=["POST"])
@login_required
def toggle_modo_casa():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        casa_id = _get_user_casa_id(conn, uid)

    if not casa_id:
        session["modo_casa"] = False
        flash("Para usar a Visão CASA, primeiro crie/entre em uma Casa em Preferências.", "warning")
        return redirect(_safe_referrer())

    session["modo_casa"] = not bool(session.get("modo_casa", False))
    return redirect(_safe_referrer())



@bp.route("/casa/criar", methods=["POST"])
@login_required
def casa_criar():
    uid = int(current_user.id)
    nome = (request.form.get("nome") or "Casa").strip() or "Casa"
    with get_db_connection() as conn:
        casa_id_atual = _get_user_casa_id(conn, uid)
        if casa_id_atual:
            flash("Você já está em uma Casa. Para criar outra, primeiro saia da atual.", "warning")
            return redirect(url_for("config.config"))

        casa_id = str(uuid.uuid4())
        codigo = _gerar_codigo_casa(conn)
        conn.execute("INSERT INTO casas (id, nome, codigo) VALUES (?, ?, ?)", (casa_id, nome, codigo))
        conn.execute("UPDATE usuarios SET casa_id = ? WHERE id = ?", (casa_id, uid))
        conn.commit()

    flash(f"Casa criada! Código: {codigo}. Peça para a outra pessoa entrar com este código.", "success")
    return redirect(url_for("config.config"))


@bp.route("/casa/entrar", methods=["POST"])
@login_required
def casa_entrar():
    uid = int(current_user.id)
    codigo = (request.form.get("codigo") or "").strip().upper()
    if not codigo:
        flash("Informe o código da Casa.", "warning")
        return redirect(url_for("config.config"))

    with get_db_connection() as conn:
        # BUGFIX: Impedir que sobrescreva uma casa existente e abandone a antiga silenciosamente
        casa_id_atual = _get_user_casa_id(conn, uid)
        if casa_id_atual:
            flash("Você já está associado a uma Casa. Para entrar em outra, primeiro saia da atual.", "warning")
            return redirect(url_for("config.config"))

        row = conn.execute("SELECT id, nome FROM casas WHERE codigo = ?", (codigo,)).fetchone()
        if not row:
            flash("Código não encontrado. Confira e tente novamente.", "danger")
            return redirect(url_for("config.config"))

        conn.execute("UPDATE usuarios SET casa_id = ? WHERE id = ?", (row["id"], uid))
        
        # NOVIDADE: Contagem de membros para uma mensagem mais acolhedora
        count_row = conn.execute("SELECT COUNT(*) as c FROM usuarios WHERE casa_id = ?", (row["id"],)).fetchone()
        count = count_row["c"] if count_row else 1
        conn.commit()

    flash(f"Você entrou na Casa: {row['nome']}. Agora vocês são {count} membro(s)!", "success")
    return redirect(url_for("config.config"))


@bp.route("/casa/sair", methods=["POST"])
@login_required
def casa_sair():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        casa_id = _get_user_casa_id(conn, uid)
        if casa_id:
            conn.execute("UPDATE usuarios SET casa_id = NULL WHERE id = ?", (uid,))
            
            # BUGFIX: Garbage Collector. Se ficar o último a sair (membros=0), apaga a casa!
            count_row = conn.execute("SELECT COUNT(*) as c FROM usuarios WHERE casa_id = ?", (casa_id,)).fetchone()
            if count_row and count_row["c"] == 0:
                conn.execute("DELETE FROM casas WHERE id = ?", (casa_id,))
                
            conn.commit()
            
    session["modo_casa"] = False
    flash("Você saiu da Casa. A Visão CASA foi desativada com sucesso.", "info")
    return redirect(url_for("config.config"))