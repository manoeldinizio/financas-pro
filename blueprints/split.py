"""
blueprints/split.py — Acerto de Contas Proporcional (v25)
Inspirado no Splitwise: divisão de despesas entre membros da casa ou pessoas externas.
"""
from __future__ import annotations

from datetime import datetime, date

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection
from services import _parse_centavos, _centavos_to_reais, _safe_ymd
from settings import APP_VERSION

bp = Blueprint("split", __name__)


# ─────────────────────────────────────────────────────────────────────────────
# Painel principal de Acertos
# ─────────────────────────────────────────────────────────────────────────────
@bp.route("/acertos", methods=["GET"])
@login_required
def acertos():
    uid = int(current_user.id)
    mes = request.args.get("mes") or datetime.now().strftime("%Y-%m")

    with get_db_connection() as conn:
        # Membros cadastrados
        membros = [dict(r) for r in conn.execute(
            "SELECT * FROM split_membros WHERE usuario_id = ? ORDER BY nome",
            (uid,)
        ).fetchall()]

        # Despesas do mês
        despesas = [dict(r) for r in conn.execute(
            """SELECT sd.*, c.nome AS cat_nome,
                      sm.nome AS pago_por_nome
               FROM split_despesas sd
               LEFT JOIN categorias c ON c.id = sd.id_categoria
               LEFT JOIN split_membros sm ON sm.id = sd.pago_por
               WHERE sd.usuario_id = ?
               AND strftime('%Y-%m', sd.data_competencia) = ?
               ORDER BY sd.data_competencia DESC""",
            (uid, mes)
        ).fetchall()]

        for d in despesas:
            d["valor_total"] = _centavos_to_reais(d.get("valor_total"), 0.0)
            # divisões dessa despesa
            divs = [dict(r) for r in conn.execute(
                """SELECT sdiv.*, sm.nome AS membro_nome
                   FROM split_divisoes sdiv
                   JOIN split_membros sm ON sm.id = sdiv.membro_id
                   WHERE sdiv.despesa_id = ?""",
                (d["id"],)
            ).fetchall()]
            for div in divs:
                div["valor"] = _centavos_to_reais(div.get("valor"), 0.0)
            d["divisoes"] = divs

        # ── Cálculo do saldo: quem deve a quem ──────────────────────────────
        # Monta mapa: membro_id → saldo líquido (positivo = a receber, negativo = a pagar)
        saldo_map: dict[int, float] = {m["id"]: 0.0 for m in membros}

        for d in despesas:
            pago_id = d.get("pago_por")
            if pago_id not in saldo_map:
                continue
            valor_total = float(d.get("valor_total") or 0.0)
            for div in d.get("divisoes", []):
                mid = div.get("membro_id")
                if mid == pago_id:
                    continue
                if div.get("pago"):
                    continue
                val = float(div.get("valor") or 0.0)
                if mid in saldo_map:
                    saldo_map[mid] -= val        # deve
                saldo_map[pago_id] += val        # a receber

        # Algoritmo de simplificação de dívidas (inspirado no Splitwise)
        acertos_list = _simplificar_dividas(membros, saldo_map)

        # Totais do mês
        total_despesas = sum(float(d.get("valor_total") or 0.0) for d in despesas)

        categorias = [dict(c) for c in conn.execute(
            "SELECT id, nome FROM categorias WHERE (usuario_id=? OR usuario_id IS NULL) AND tipo='Despesa' AND COALESCE(ativo,1)=1 ORDER BY nome",
            (uid,)
        ).fetchall()]

        return render_template(
            "acertos.html",
            membros=membros,
            despesas=despesas,
            acertos_list=acertos_list,
            saldo_map=saldo_map,
            mes=mes,
            total_despesas=total_despesas,
            categorias=categorias,
            app_version=APP_VERSION,
            now=datetime.now().strftime('%Y-%m-%d'),
        )


def _simplificar_dividas(membros, saldo_map):
    """Algoritmo greedy de simplificação de dívidas (O(n log n)).
    Retorna lista de {'de': nome_quem_paga, 'para': nome_quem_recebe, 'valor': float}.
    """
    id_to_nome = {m["id"]: m["nome"] for m in membros}
    credores = []   # (saldo, id) — quem tem a receber
    devedores = []  # (saldo, id) — quem deve

    for mid, saldo in saldo_map.items():
        if saldo > 0.005:
            credores.append([saldo, mid])
        elif saldo < -0.005:
            devedores.append([-saldo, mid])

    credores.sort(reverse=True)
    devedores.sort(reverse=True)

    resultado = []
    i, j = 0, 0
    while i < len(credores) and j < len(devedores):
        valor_c = credores[i][0]
        valor_d = devedores[j][0]
        valor_tx = min(valor_c, valor_d)

        if valor_tx > 0.005:
            resultado.append({
                "de": id_to_nome.get(devedores[j][1], "?"),
                "para": id_to_nome.get(credores[i][1], "?"),
                "valor": round(valor_tx, 2),
            })

        credores[i][0] -= valor_tx
        devedores[j][0] -= valor_tx

        if credores[i][0] < 0.005:
            i += 1
        if devedores[j][0] < 0.005:
            j += 1

    return resultado


# ─────────────────────────────────────────────────────────────────────────────
# CRUD Membros
# ─────────────────────────────────────────────────────────────────────────────
@bp.route("/acertos/membros/adicionar", methods=["POST"])
@login_required
def adicionar_membro():
    uid = int(current_user.id)
    nome = (request.form.get("nome") or "").strip()
    email = (request.form.get("email") or "").strip() or None
    if not nome:
        flash("Nome do membro é obrigatório.", "warning")
        return redirect(url_for("split.acertos"))

    with get_db_connection() as conn:
        # Verifica duplicata
        existe = conn.execute(
            "SELECT 1 FROM split_membros WHERE usuario_id=? AND LOWER(nome)=LOWER(?)",
            (uid, nome)
        ).fetchone()
        if existe:
            flash(f"Membro '{nome}' já existe.", "warning")
        else:
            conn.execute(
                "INSERT INTO split_membros (usuario_id, nome, email) VALUES (?,?,?)",
                (uid, nome, email)
            )
            conn.commit()
            flash(f"Membro '{nome}' adicionado.", "success")

    return redirect(url_for("split.acertos"))


@bp.route("/acertos/membros/remover/<int:mid>", methods=["POST"])
@login_required
def remover_membro(mid: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        conn.execute(
            "DELETE FROM split_membros WHERE id=? AND usuario_id=?",
            (mid, uid)
        )
        conn.commit()
    flash("Membro removido.", "success")
    return redirect(url_for("split.acertos"))


# ─────────────────────────────────────────────────────────────────────────────
# CRUD Despesas Split
# ─────────────────────────────────────────────────────────────────────────────
@bp.route("/acertos/despesas/adicionar", methods=["POST"])
@login_required
def adicionar_despesa():
    uid = int(current_user.id)
    descricao = (request.form.get("descricao") or "").strip()
    valor_total = _parse_centavos(request.form.get("valor_total") or "0")
    data_comp = _safe_ymd(request.form.get("data_competencia") or date.today().isoformat())
    id_categoria = request.form.get("id_categoria") or None
    pago_por = request.form.get("pago_por") or None
    tipo_split = request.form.get("tipo_split") or "igual"  # igual | percentual | personalizado
    mes = request.form.get("mes") or datetime.now().strftime("%Y-%m")

    if not descricao:
        flash("Descrição obrigatória.", "warning")
        return redirect(url_for("split.acertos", mes=mes))
    if not pago_por:
        flash("Selecione quem pagou.", "warning")
        return redirect(url_for("split.acertos", mes=mes))

    with get_db_connection() as conn:
        # Valida membro
        membro_pago = conn.execute(
            "SELECT id FROM split_membros WHERE id=? AND usuario_id=?",
            (int(pago_por), uid)
        ).fetchone()
        if not membro_pago:
            flash("Membro 'pago por' inválido.", "danger")
            return redirect(url_for("split.acertos", mes=mes))

        # Cria a despesa
        cur = conn.execute(
            """INSERT INTO split_despesas
               (descricao, valor_total, data_competencia, id_categoria, pago_por, usuario_id)
               VALUES (?,?,?,?,?,?)""",
            (descricao, int(valor_total), data_comp,
             int(id_categoria) if id_categoria else None,
             int(pago_por), uid)
        )
        despesa_id = cur.lastrowid

        # Membros a dividir
        membros_ids_raw = request.form.getlist("membros_div") or []
        if not membros_ids_raw:
            # divide com todos os membros
            membros_ids_raw = [str(r["id"]) for r in conn.execute(
                "SELECT id FROM split_membros WHERE usuario_id=?", (uid,)
            ).fetchall()]

        membros_ids = []
        for m in membros_ids_raw:
            try:
                membros_ids.append(int(m))
            except (ValueError, TypeError):
                pass

        if not membros_ids:
            conn.execute("DELETE FROM split_despesas WHERE id=?", (despesa_id,))
            conn.commit()
            flash("Adicione ao menos um membro para dividir.", "warning")
            return redirect(url_for("split.acertos", mes=mes))

        n = len(membros_ids)
        valor_abs = abs(int(valor_total))

        if tipo_split == "igual":
            base = valor_abs // n
            resto = valor_abs % n
            for idx, mid in enumerate(membros_ids):
                v = base + (resto if idx == 0 else 0)
                conn.execute(
                    "INSERT INTO split_divisoes (despesa_id, membro_id, valor, percentual) VALUES (?,?,?,?)",
                    (despesa_id, mid, v, round(100.0 / n, 2))
                )
        elif tipo_split == "percentual":
            for mid in membros_ids:
                pct_key = f"pct_{mid}"
                pct = float(request.form.get(pct_key) or (100.0 / n))
                v = int(round(valor_abs * pct / 100))
                conn.execute(
                    "INSERT INTO split_divisoes (despesa_id, membro_id, valor, percentual) VALUES (?,?,?,?)",
                    (despesa_id, mid, v, pct)
                )
        else:  # personalizado
            for mid in membros_ids:
                val_key = f"val_{mid}"
                v = _parse_centavos(request.form.get(val_key) or "0")
                pct = round(abs(int(v)) / valor_abs * 100, 2) if valor_abs else 0.0
                conn.execute(
                    "INSERT INTO split_divisoes (despesa_id, membro_id, valor, percentual) VALUES (?,?,?,?)",
                    (despesa_id, mid, abs(int(v)), pct)
                )

        conn.commit()
    flash(f"Despesa '{descricao}' registrada e dividida.", "success")
    return redirect(url_for("split.acertos", mes=mes))


@bp.route("/acertos/despesas/remover/<int:did>", methods=["POST"])
@login_required
def remover_despesa(did: int):
    uid = int(current_user.id)
    mes = request.form.get("mes") or datetime.now().strftime("%Y-%m")
    with get_db_connection() as conn:
        conn.execute(
            "DELETE FROM split_despesas WHERE id=? AND usuario_id=?",
            (did, uid)
        )
        conn.commit()
    flash("Despesa removida.", "success")
    return redirect(url_for("split.acertos", mes=mes))


@bp.route("/acertos/divisoes/pagar/<int:div_id>", methods=["POST"])
@login_required
def marcar_pago(div_id: int):
    """Marca uma divisão individual como paga."""
    uid = int(current_user.id)
    mes = request.form.get("mes") or datetime.now().strftime("%Y-%m")
    with get_db_connection() as conn:
        # Verifica que a despesa pertence ao usuário
        div_row = conn.execute(
            """SELECT sdiv.id FROM split_divisoes sdiv
               JOIN split_despesas sd ON sd.id = sdiv.despesa_id
               WHERE sdiv.id=? AND sd.usuario_id=?""",
            (div_id, uid)
        ).fetchone()
        if div_row:
            conn.execute(
                "UPDATE split_divisoes SET pago=1, data_pagamento=? WHERE id=?",
                (date.today().isoformat(), div_id)
            )
            conn.commit()
            flash("Pagamento registrado.", "success")
    return redirect(url_for("split.acertos", mes=mes))


# ─────────────────────────────────────────────────────────────────────────────
# API: resumo do mês em JSON
# ─────────────────────────────────────────────────────────────────────────────
@bp.route("/api/split/resumo")
@login_required
def api_resumo():
    uid = int(current_user.id)
    mes = request.args.get("mes") or datetime.now().strftime("%Y-%m")

    with get_db_connection() as conn:
        membros = [dict(r) for r in conn.execute(
            "SELECT * FROM split_membros WHERE usuario_id=?", (uid,)
        ).fetchall()]

        total_pendente = conn.execute(
            """SELECT COALESCE(SUM(sdiv.valor), 0) AS t
               FROM split_divisoes sdiv
               JOIN split_despesas sd ON sd.id = sdiv.despesa_id
               WHERE sd.usuario_id=?
               AND strftime('%Y-%m', sd.data_competencia)=?
               AND sdiv.pago=0""",
            (uid, mes)
        ).fetchone()["t"]

        return jsonify({
            "membros": len(membros),
            "total_pendente": _centavos_to_reais(total_pendente, 0.0),
            "mes": mes,
        })
