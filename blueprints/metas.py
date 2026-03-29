from __future__ import annotations

import logging
import requests
_log = logging.getLogger(__name__)

from datetime import datetime

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection
from settings import APP_VERSION
from services import _parse_centavos, _centavos_to_reais

bp = Blueprint("metas", __name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ensure_metas_table(conn) -> None:
    """Cria as tabelas de metas se não existirem (migração automática)."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS metas (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id      INTEGER NOT NULL,
            nome            TEXT    NOT NULL,
            descricao       TEXT,
            valor_alvo      INTEGER NOT NULL DEFAULT 0,
            valor_atual     INTEGER NOT NULL DEFAULT 0,
            data_prazo      TEXT,
            icone           TEXT    DEFAULT '🎯',
            cor             TEXT    DEFAULT 'info',
            ativa           INTEGER NOT NULL DEFAULT 1,
            created_at      TEXT    NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS metas_aportes (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            meta_id     INTEGER NOT NULL,
            usuario_id  INTEGER NOT NULL,
            valor       INTEGER NOT NULL,
            data        TEXT    NOT NULL,
            nota        TEXT,
            FOREIGN KEY (meta_id)     REFERENCES metas(id) ON DELETE CASCADE,
            FOREIGN KEY (usuario_id)  REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)
    # FIX DB-003: Criando a tabela de aportes automáticos que estava faltando para a v26
    conn.execute("""
        CREATE TABLE IF NOT EXISTS metas_aportes_auto (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            meta_id     INTEGER NOT NULL,
            usuario_id  INTEGER NOT NULL,
            tipo        TEXT    NOT NULL DEFAULT 'fixo',
            valor       INTEGER,
            percentual  REAL,
            ativo       INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (meta_id)     REFERENCES metas(id) ON DELETE CASCADE,
            FOREIGN KEY (usuario_id)  REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)


def _recalc_meta(conn, meta_id: int, usuario_id: int) -> None:
    """Recalcula valor_atual da meta somando todos os aportes."""
    row = conn.execute(
        "SELECT COALESCE(SUM(valor),0) AS total FROM metas_aportes WHERE meta_id = ? AND usuario_id = ?",
        (meta_id, usuario_id)
    ).fetchone()
    conn.execute(
        "UPDATE metas SET valor_atual = ? WHERE id = ? AND usuario_id = ?",
        (int(row["total"] or 0), meta_id, usuario_id)
    )


# ---------------------------------------------------------------------------
# Rotas
# ---------------------------------------------------------------------------

@bp.route("/metas", methods=["GET"])
@login_required
def metas():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _ensure_metas_table(conn)
        conn.commit()

        rows = conn.execute(
            "SELECT * FROM metas WHERE usuario_id = ? ORDER BY ativa DESC, data_prazo ASC, id DESC",
            (uid,)
        ).fetchall()

        metas_list = []
        for m in rows:
            d = dict(m)
            d["valor_alvo"]   = _centavos_to_reais(d.get("valor_alvo"),  0.0)
            d["valor_atual"]  = _centavos_to_reais(d.get("valor_atual"), 0.0)
            d["pct"] = min(100.0, (d["valor_atual"] / d["valor_alvo"] * 100.0)) if d["valor_alvo"] > 0 else 0.0
            d["falta"] = max(0.0, d["valor_alvo"] - d["valor_atual"])

            # Dias restantes
            if d.get("data_prazo"):
                try:
                    prazo = datetime.strptime(d["data_prazo"], "%Y-%m-%d").date()
                    d["dias_restantes"] = (prazo - datetime.now().date()).days
                except (requests.exceptions.RequestException, ConnectionError, TimeoutError):
                    _log.warning('[metas] Erro silencioso em: d[dias_restantes] = (prazo - datetime.now().date()')
                    d["dias_restantes"] = None
            else:
                d["dias_restantes"] = None

            # Últimos 3 aportes
            aportes = conn.execute(
                "SELECT * FROM metas_aportes WHERE meta_id = ? AND usuario_id = ? ORDER BY id DESC LIMIT 5",
                (d["id"], uid)
            ).fetchall()
            d["aportes"] = [{"id": a["id"], "valor": _centavos_to_reais(a["valor"], 0.0),
                              "data": a["data"], "nota": a["nota"]} for a in aportes]
            metas_list.append(d)

        # KPIs resumo
        total_alvo   = sum(m["valor_alvo"]  for m in metas_list if m["ativa"])
        total_atual  = sum(m["valor_atual"] for m in metas_list if m["ativa"])
        metas_concluidas = sum(1 for m in metas_list if m["pct"] >= 100 and m["ativa"])

    return render_template(
        "metas.html",
        metas=metas_list,
        total_alvo=total_alvo,
        total_atual=total_atual,
        metas_concluidas=metas_concluidas,
        app_version=APP_VERSION,
    )


@bp.route("/metas/nova", methods=["POST"])
@login_required
def nova_meta():
    uid = int(current_user.id)
    nome = (request.form.get("nome") or "").strip()
    if not nome:
        flash("Nome da meta é obrigatório.", "warning")
        return redirect(url_for("metas.metas"))

    with get_db_connection() as conn:
        _ensure_metas_table(conn)
        valor_alvo = _parse_centavos(request.form.get("valor_alvo"))
        data_prazo = request.form.get("data_prazo") or None
        descricao  = (request.form.get("descricao") or "").strip() or None
        icone      = (request.form.get("icone") or "🎯").strip()
        cor        = (request.form.get("cor") or "info").strip()

        conn.execute(
            "INSERT INTO metas (usuario_id, nome, descricao, valor_alvo, data_prazo, icone, cor) VALUES (?,?,?,?,?,?,?)",
            (uid, nome, descricao, valor_alvo, data_prazo, icone, cor)
        )
        conn.commit()
        flash(f"Meta '{nome}' criada com sucesso! 🎯", "success")
    return redirect(url_for("metas.metas"))


@bp.route("/metas/<int:meta_id>/aporte", methods=["POST"])
@login_required
def aporte_meta(meta_id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _ensure_metas_table(conn)
        ok = conn.execute("SELECT id FROM metas WHERE id = ? AND usuario_id = ?", (meta_id, uid)).fetchone()
        if not ok:
            flash("Meta não encontrada.", "warning")
            return redirect(url_for("metas.metas"))

        valor = _parse_centavos(request.form.get("valor"))
        if valor <= 0:
            flash("Valor do aporte deve ser positivo.", "warning")
            return redirect(url_for("metas.metas"))

        data  = request.form.get("data") or datetime.now().strftime("%Y-%m-%d")
        nota  = (request.form.get("nota") or "").strip() or None

        conn.execute(
            "INSERT INTO metas_aportes (meta_id, usuario_id, valor, data, nota) VALUES (?,?,?,?,?)",
            (meta_id, uid, valor, data, nota)
        )
        _recalc_meta(conn, meta_id, uid)
        conn.commit()
        flash("Aporte registrado! 💰", "success")
    return redirect(url_for("metas.metas"))


@bp.route("/metas/<int:meta_id>/deletar", methods=["POST"])
@login_required
def deletar_meta(meta_id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _ensure_metas_table(conn)
        conn.execute("DELETE FROM metas WHERE id = ? AND usuario_id = ?", (meta_id, uid))
        conn.commit()
        flash("Meta removida.", "info")
    return redirect(url_for("metas.metas"))


@bp.route("/metas/<int:meta_id>/toggle", methods=["POST"])
@login_required
def toggle_meta(meta_id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _ensure_metas_table(conn)
        m = conn.execute("SELECT ativa FROM metas WHERE id = ? AND usuario_id = ?", (meta_id, uid)).fetchone()
        if m:
            nova = 0 if int(m["ativa"]) else 1
            conn.execute("UPDATE metas SET ativa = ? WHERE id = ? AND usuario_id = ?", (nova, meta_id, uid))
            conn.commit()
    return redirect(url_for("metas.metas"))


# ── v26: API de aporte automático ─────────────────────────────────────────
@bp.route("/api/metas/aporte-auto", methods=["POST"])
@login_required
def api_aporte_auto():
    from flask import request as req, jsonify
    uid = int(current_user.id)
    data = req.get_json(silent=True) or {}
    meta_id = data.get("meta_id")
    tipo = data.get("tipo", "fixo")
    
    if not meta_id:
        return jsonify({"erro": "meta_id obrigatório"}), 400
        
    with get_db_connection() as conn:
        _ensure_metas_table(conn)  # Garantimos que a tabela existe antes de consultar
        meta = conn.execute("SELECT id FROM metas WHERE id=? AND usuario_id=?", (meta_id, uid)).fetchone()
        if not meta:
            return jsonify({"erro": "Meta não encontrada"}), 404
            
        existing = conn.execute(
            "SELECT id FROM metas_aportes_auto WHERE meta_id=? AND usuario_id=?", (meta_id, uid)
        ).fetchone()
        
        # FIX API-001: Correção do ValueError na conversão de string com vírgulas para float
        if tipo == "fixo":
            valor = _parse_centavos(data.get("valor"))
            pct = None
        else:
            valor = None
            try:
                # Troca vírgula por ponto para suportar decimais PT-BR
                pct = float(str(data.get("percentual") or 0).replace(",", "."))
            except ValueError:
                _log.warning('[metas] Erro silencioso em: pct = float(str(data.get(percentual) or 0).replace')
                pct = 0.0

        if existing:
            conn.execute(
                "UPDATE metas_aportes_auto SET tipo=?, valor=?, percentual=?, ativo=1 WHERE id=?",
                (tipo, valor, pct, existing["id"])
            )
        else:
            conn.execute(
                "INSERT INTO metas_aportes_auto (meta_id, usuario_id, tipo, valor, percentual) VALUES (?,?,?,?,?)",
                (meta_id, uid, tipo, valor, pct)
            )
        conn.commit()
    return jsonify({"ok": True})