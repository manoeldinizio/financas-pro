from __future__ import annotations

import logging
import re
from datetime import datetime

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import _ensure_user_config, get_db_connection
from settings import APP_VERSION

_log = logging.getLogger(__name__)
from common import (
    _fetch_categorias_com_subs,
    _fetch_orcamentos_map,
    _fetch_realizado_map,
    _orcamento_total_por_categoria,
    _visao_where,
)
from services import _add_months, _parse_centavos

bp = Blueprint("orcamento", __name__)


@bp.route("/orcamento", methods=["GET", "POST"])
@login_required
def orcamento():
    uid = int(current_user.id)
    mes = request.args.get("mes") or datetime.now().strftime("%Y-%m")

    with get_db_connection() as conn:
        cfg = _ensure_user_config(conn, uid)

        if request.method == "POST":
            mes = (request.form.get("mes") or mes).strip()
            acao = (request.form.get("acao") or "").strip()

            # Ação: copiar metas do mês anterior
            if acao == "copiar_mes_anterior" and re.fullmatch(r"\d{4}-\d{2}", mes):
                prev = _add_months(mes + "-01", -1)[:7]
                rows_prev = conn.execute(
                    "SELECT id_categoria, id_subcategoria, valor FROM orcamentos WHERE usuario_id = ? AND ano_mes = ?",
                    (uid, prev),
                ).fetchall()

                # FIX UX-002: Feedback real caso o mês anterior esteja vazio
                if not rows_prev:
                    flash(f"Nenhuma meta encontrada em {prev} para copiar.", "info")
                    return redirect(url_for("orcamento.orcamento", mes=mes))

                for r in rows_prev:
                    cid = int(r["id_categoria"])
                    sid = r["id_subcategoria"]
                    val = int(r["valor"] or 0)

                    if sid is None:
                        existing = conn.execute(
                            "SELECT id FROM orcamentos WHERE usuario_id=? AND ano_mes=? AND id_categoria=? AND id_subcategoria IS NULL",
                            (uid, mes, cid),
                        ).fetchone()
                        if existing:
                            conn.execute("UPDATE orcamentos SET valor=? WHERE id=?", (val, existing["id"]))
                        else:
                            conn.execute(
                                "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) VALUES (?, ?, ?, NULL, ?)",
                                (uid, mes, cid, val),
                            )
                    else:
                        conn.execute(
                            "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) "
                            "VALUES (?, ?, ?, ?, ?) "
                            "ON CONFLICT(usuario_id, ano_mes, id_categoria, id_subcategoria) DO UPDATE SET valor=excluded.valor",
                            (uid, mes, cid, int(sid), val),
                        )

                conn.commit()
                flash(f"Metas copiadas de {prev} para {mes}.", "success")
                return redirect(url_for("orcamento.orcamento", mes=mes))

            # ── NOVO v21: Preenchimento Preditivo Ponderado ───────────────────
            if acao == "preencher_preditivo" and re.fullmatch(r"\d{4}-\d{2}", mes):
                from services_v21_additions import orcamento_preditivo_ponderado
                sugestoes = orcamento_preditivo_ponderado(conn, uid, mes)
                inseridos = 0
                for cid, val in sugestoes.items():
                    if val <= 0:
                        continue
                    # Só preenche se ainda não houver valor definido
                    existing = conn.execute(
                        "SELECT id, valor FROM orcamentos WHERE usuario_id=? AND ano_mes=? "
                        "AND id_categoria=? AND id_subcategoria IS NULL",
                        (uid, mes, cid),
                    ).fetchone()
                    if existing and int(existing["valor"] or 0) != 0:
                        continue  # já preenchido, preserva
                    if existing:
                        conn.execute("UPDATE orcamentos SET valor=? WHERE id=?", (val, existing["id"]))
                    else:
                        conn.execute(
                            "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) "
                            "VALUES (?, ?, ?, NULL, ?)",
                            (uid, mes, cid, val),
                        )
                    inseridos += 1
                conn.commit()
                if inseridos > 0:
                    flash(f"✨ Previsão Inteligente: {inseridos} categoria(s) preenchida(s) automaticamente para {mes}.", "success")
                else:
                    flash("✨ Previsão Inteligente: O orçamento já estava preenchido ou não há dados suficientes.", "info")
                return redirect(url_for("orcamento.orcamento", mes=mes))

            # Atualiza configuração
            incluir_pendentes_flag = 1 if request.form.get("incluir_pendentes") else 0
            conn.execute(
                "UPDATE configuracoes SET incluir_pendentes_orcamento = ? WHERE usuario_id = ?",
                (incluir_pendentes_flag, uid),
            )

            # FIX SEC-001: Valida se as categorias/subs enviadas no form realmente pertencem a este usuário ou são globais
            valid_cats = {r["id"] for r in conn.execute("SELECT id FROM categorias WHERE (usuario_id=? OR usuario_id IS NULL)", (uid,)).fetchall()}
            valid_subs = {r["id"]: r["id_categoria"] for r in conn.execute("SELECT id, id_categoria FROM subcategorias WHERE (usuario_id=? OR usuario_id IS NULL)", (uid,)).fetchall()}

            # Salvar metas (categoria e sub)
            for k, v in request.form.items():
                if not k.startswith("orc_"):
                    continue

                raw = (v or "").strip()
                # FIX UX-001: Impede metas negativas forçando valor absoluto
                val = abs(_parse_centavos(raw)) if raw else 0

                if k.startswith("orc_cat_"):
                    cat_id = int(k.split("_")[-1])
                    if cat_id not in valid_cats:
                        continue
                        
                    existing = conn.execute(
                        "SELECT id FROM orcamentos WHERE usuario_id=? AND ano_mes=? AND id_categoria=? AND id_subcategoria IS NULL",
                        (uid, mes, cat_id),
                    ).fetchone()
                    
                    if existing:
                        # FIX DB-001: Se o usuário zerou a meta, apagamos do banco para economizar espaço
                        if val == 0:
                            conn.execute("DELETE FROM orcamentos WHERE id=?", (existing["id"],))
                        else:
                            conn.execute("UPDATE orcamentos SET valor=? WHERE id=?", (val, existing["id"]))
                    elif val > 0:
                        conn.execute(
                            "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) VALUES (?, ?, ?, NULL, ?)",
                            (uid, mes, cat_id, val),
                        )

                elif k.startswith("orc_sub_"):
                    sid = int(k.split("_")[-1])
                    if sid not in valid_subs:
                        continue
                        
                    # FIX DB-001: Limpeza automática do banco se zerar a subcategoria
                    if val == 0:
                        conn.execute("DELETE FROM orcamentos WHERE usuario_id=? AND ano_mes=? AND id_categoria=? AND id_subcategoria=?", (uid, mes, valid_subs[sid], sid))
                    else:
                        conn.execute(
                            "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) "
                            "VALUES (?, ?, ?, ?, ?) "
                            "ON CONFLICT(usuario_id, ano_mes, id_categoria, id_subcategoria) DO UPDATE SET valor=excluded.valor",
                            (uid, mes, valid_subs[sid], sid, val),
                        )

            conn.commit()
            flash("Orçamento atualizado!", "success")
            return redirect(url_for("orcamento.orcamento", mes=mes))

        # GET
        incluir_pendentes = bool(cfg.get("incluir_pendentes_orcamento", 1))
        categorias = _fetch_categorias_com_subs(conn, uid)
        orc_map = _fetch_orcamentos_map(conn, uid, mes)
        _, __, modo_casa, casa_id = _visao_where(conn, uid)
        real_map = _fetch_realizado_map(conn, uid, mes, incluir_pendentes, casa_id if modo_casa else None)
        orc_cat_total = _orcamento_total_por_categoria(categorias, orc_map)

        total_orc_rec = total_orc_desp = total_real_rec = total_real_desp = 0.0
        for c in categorias:
            cid = int(c["id"])
            tipo = c.get("tipo")
            orc_cat = float(orc_cat_total.get(cid, 0.0) or 0.0)
            # "real_map" é indexado por (id_categoria, id_subcategoria). Para o total da categoria,
            # somamos o valor da própria categoria (sid=None) e todas as subcategorias.
            real_cat = float(real_map.get((cid, None), 0.0) or 0.0)
            for s in c.get("subs", []) or []:
                try:
                    real_cat += float(real_map.get((cid, int(s["id"])), 0.0) or 0.0)
                except Exception as _e:
                    _log.debug("[orcamento] real_cat sub id=%s: %s", s.get("id"), _e)
                    continue
            if tipo == "Receita":
                total_orc_rec += orc_cat
                total_real_rec += real_cat
            else:
                total_orc_desp += abs(orc_cat)
                total_real_desp += abs(real_cat)

        return render_template(
            "orcamento.html",
            app_version=APP_VERSION,
            mes=mes,
            categorias=categorias,
            orc_map=orc_map,
            real_map=real_map,
            orc_cat_total=orc_cat_total,
            incluir_pendentes=incluir_pendentes,
            total_orc_rec=total_orc_rec,
            total_orc_desp=total_orc_desp,
            total_real_rec=total_real_rec,
            total_real_desp=total_real_desp,
        )


# ── NOVO v21: API para sugestão preditiva por categoria ──────────────────────
@bp.route("/api/orcamento/sugestao_preditiva")
@login_required
def api_sugestao_preditiva():
    """Retorna sugestão preditiva ponderada para uma categoria específica.
    Query params: cat_id (int), mes (YYYY-MM)
    """
    from flask import jsonify
    from services_v21_additions import orcamento_preditivo_ponderado
    uid = int(current_user.id)
    cat_id = request.args.get("cat_id", type=int)
    mes = (request.args.get("mes") or "").strip()
    if not cat_id or not mes:
        return jsonify({"ok": False, "error": "cat_id e mes obrigatórios"}), 400
    with get_db_connection() as conn:
        sugestoes = orcamento_preditivo_ponderado(conn, uid, mes)
    valor = sugestoes.get(cat_id, 0)
    return jsonify({
        "ok": True,
        "cat_id": cat_id,
        "mes": mes,
        "valor_centavos": valor,
        "valor_reais": round(valor / 100, 2),
    })