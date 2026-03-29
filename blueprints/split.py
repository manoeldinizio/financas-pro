"""
blueprints/split.py — Acerto de Contas Proporcional (v25 Turbinado)
Inspirado no Splitwise: divisão de despesas entre membros da casa ou pessoas externas,
agora com sincronização automática para o Orçamento principal.
"""
from __future__ import annotations

import logging
from datetime import datetime, date

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection
from services import _parse_centavos, _centavos_to_reais, _safe_ymd, _normalizar_valor_por_categoria
from common import _inserir_lancamento, _fetch_categorias_visiveis
import sqlite3

_log = logging.getLogger(__name__)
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
            valor_total_cent = abs(int(d.get("valor_total") or 0))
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
                valor_div_cent = abs(int(div.get("valor") or 0))
                percentual = div.get("percentual")
                if percentual is None:
                    percentual = round((valor_div_cent / valor_total_cent) * 100, 2) if valor_total_cent else 0.0
                div["percentual"] = float(percentual or 0.0)
                div["valor"] = _centavos_to_reais(div.get("valor"), 0.0)
            d["divisoes"] = divs

        # ── Cálculo do saldo: quem deve a quem (apenas pendentes) ───────────
        saldo_map: dict[int, float] = {m["id"]: 0.0 for m in membros}

        for d in despesas:
            pago_id = d.get("pago_por")
            if pago_id not in saldo_map:
                continue
            
            for div in d.get("divisoes", []):
                mid = div.get("membro_id")
                # BUGFIX: Dívidas já pagas ou da própria pessoa não entram no saldo pendente ativo
                if mid == pago_id or div.get("pago"):
                    continue
                    
                val = float(div.get("valor") or 0.0)
                if mid in saldo_map:
                    saldo_map[mid] -= val        # Quem não pagou, deve
                saldo_map[pago_id] += val        # Quem pagou a conta inteira, tem a receber

        # Algoritmo de simplificação de dívidas
        acertos_list = _simplificar_dividas(membros, saldo_map)

        # Totais do mês
        total_despesas = sum(float(d.get("valor_total") or 0.0) for d in despesas)

        categorias = [dict(c) for c in _fetch_categorias_visiveis(conn, uid) if c.get("tipo") == "Despesa"]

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
    """Algoritmo greedy de simplificação de dívidas."""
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
    
    # NOVIDADE: Validação nativa para identificar o "eu" do sistema
    is_usuario_principal = 1 if request.form.get("is_eu") else 0
    
    if not nome:
        flash("Nome do membro é obrigatório.", "warning")
        return redirect(url_for("split.acertos"))

    with get_db_connection() as conn:
        # Se marcou como principal, desmarca o anterior
        if is_usuario_principal:
            try:
                conn.execute("UPDATE split_membros SET is_usuario_principal = 0 WHERE usuario_id = ?", (uid,))
            except Exception as _e:
                _log.warning("[split] Falha ao desmarcar principal anterior uid=%s: %s", uid, _e)

        existe = conn.execute(
            "SELECT 1 FROM split_membros WHERE usuario_id=? AND LOWER(nome)=LOWER(?)",
            (uid, nome)
        ).fetchone()
        
        if existe:
            flash(f"Membro '{nome}' já existe.", "warning")
        else:
            try:
                conn.execute(
                    "INSERT INTO split_membros (usuario_id, nome, email, is_usuario_principal) VALUES (?,?,?,?)",
                    (uid, nome, email, is_usuario_principal)
                )
            except Exception as _e:
                # Fallback caso a migração da coluna is_usuario_principal ainda não tenha rodado
                _log.warning("[split] Coluna is_usuario_principal ausente, usando INSERT sem ela: %s", _e)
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
    tipo_split = request.form.get("tipo_split") or "igual" 
    mes = request.form.get("mes") or datetime.now().strftime("%Y-%m")

    # Flag para sincronizar com o orçamento principal
    sincronizar_orcamento = 1 if request.form.get("sincronizar_orcamento") else 0

    if not descricao:
        flash("Descrição obrigatória.", "warning")
        return redirect(url_for("split.acertos", mes=mes))
    if not pago_por:
        flash("Selecione quem pagou.", "warning")
        return redirect(url_for("split.acertos", mes=mes))

    with get_db_connection() as conn:
        # Puxa o membro que é "eu" no sistema para poder sincronizar
        try:
            eu_row = conn.execute("SELECT id FROM split_membros WHERE usuario_id=? AND is_usuario_principal=1", (uid,)).fetchone()
            meu_membro_id = int(eu_row["id"]) if eu_row else None
        except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError):
            _log.warning('[split] Erro silencioso em: meu_membro_id = int(eu_row[id]) if eu_row else Non')
            meu_membro_id = None

        membro_pago = conn.execute(
            "SELECT id FROM split_membros WHERE id=? AND usuario_id=?",
            (int(pago_por), uid)
        ).fetchone()
        
        if not membro_pago:
            flash("Membro 'pago por' inválido.", "danger")
            return redirect(url_for("split.acertos", mes=mes))

        cur = conn.execute(
            """INSERT INTO split_despesas
               (descricao, valor_total, data_competencia, id_categoria, pago_por, usuario_id)
               VALUES (?,?,?,?,?,?)""",
            (descricao, int(valor_total), data_comp,
             int(id_categoria) if id_categoria else None,
             int(pago_por), uid)
        )
        despesa_id = cur.lastrowid

        membros_ids_raw = request.form.getlist("membros_div") or []
        if not membros_ids_raw:
            membros_ids_raw = [str(r["id"]) for r in conn.execute(
                "SELECT id FROM split_membros WHERE usuario_id=?", (uid,)
            ).fetchall()]

        membros_ids = []
        for m in membros_ids_raw:
            try:
                membros_ids.append(int(m))
            except (ValueError, TypeError):
                _log.warning('[split] Erro silencioso em: membros_ids.append(int(m))')
                pass

        if not membros_ids:
            conn.execute("DELETE FROM split_despesas WHERE id=?", (despesa_id,))
            conn.commit()
            flash("Adicione ao menos um membro para dividir.", "warning")
            return redirect(url_for("split.acertos", mes=mes))

        n = len(membros_ids)
        valor_abs = abs(int(valor_total))
        soma_verificacao = 0
        minha_parte = 0

        # Criação das divisões
        if tipo_split == "igual":
            base = valor_abs // n
            resto = valor_abs % n
            for idx, mid in enumerate(membros_ids):
                v = base + (resto if idx == 0 else 0)
                conn.execute(
                    "INSERT INTO split_divisoes (despesa_id, membro_id, valor, percentual) VALUES (?,?,?,?)",
                    (despesa_id, mid, v, round(100.0 / n, 2))
                )
                if mid == meu_membro_id: minha_parte = v

        elif tipo_split == "percentual":
            for mid in membros_ids:
                pct = float(request.form.get(f"pct_{mid}") or (100.0 / n))
                v = int(round(valor_abs * pct / 100))
                soma_verificacao += v
                conn.execute(
                    "INSERT INTO split_divisoes (despesa_id, membro_id, valor, percentual) VALUES (?,?,?,?)",
                    (despesa_id, mid, v, pct)
                )
                if mid == meu_membro_id: minha_parte = v
                
        else:  # personalizado
            for mid in membros_ids:
                v = _parse_centavos(request.form.get(f"val_{mid}") or "0")
                pct = round(abs(int(v)) / max(1, valor_abs) * 100, 2)
                soma_verificacao += abs(int(v))
                conn.execute(
                    "INSERT INTO split_divisoes (despesa_id, membro_id, valor, percentual) VALUES (?,?,?,?)",
                    (despesa_id, mid, abs(int(v)), pct)
                )
                if mid == meu_membro_id: minha_parte = abs(int(v))
                
            # MELHORIA: Proteção contra matemática inválida do usuário
            if abs(soma_verificacao - valor_abs) > 5: 
                conn.execute("DELETE FROM split_despesas WHERE id=?", (despesa_id,))
                conn.commit()
                flash(f"A soma das partes personalizadas não bate com o valor total de {_centavos_to_reais(valor_abs)}.", "danger")
                return redirect(url_for("split.acertos", mes=mes))

        # NOVIDADE: Sincronização Mestre! Lança a quota parte no Orçamento
        if sincronizar_orcamento and minha_parte > 0 and id_categoria:
            valor_real = _normalizar_valor_por_categoria(conn, int(id_categoria), minha_parte)
            
            conta_padrao = conn.execute("SELECT id FROM contas WHERE usuario_id=? LIMIT 1", (uid,)).fetchone()
            meio = f"conta_{conta_padrao['id']}" if conta_padrao else "dinheiro"
            
            _inserir_lancamento(
                conn, uid, valor_real, f"{descricao} (Minha quota Split)", None, 
                int(id_categoria), None, meio, data_comp, data_comp, None, "SIM", 0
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
            flash("Pagamento registrado. Seu saldo pendente com esta pessoa foi atualizado.", "success")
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