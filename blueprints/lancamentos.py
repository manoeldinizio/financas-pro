from __future__ import annotations

import logging
import re
import uuid

_log = logging.getLogger(__name__)

from datetime import datetime, date, timedelta

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection
from settings import APP_VERSION
from common import (
    _get_user_casa_id,
    _visao_where,
    _validar_categoria_subcategoria,
    _inserir_lancamento,
    _ajustar_saldo_por_edicao_lancamento,
)
from services import (
    _parse_centavos,
    _centavos_to_reais,
    _normalizar_valor_por_categoria,
    _safe_ymd,
    _ym_from_date,
    _add_months,
    _cartao_id_from_meio,
    _calcular_ano_mes_fatura,
    _calcular_ano_mes_ciclo,
    _ajustar_saldo_conta,
)

bp = Blueprint("lancamentos", __name__)


# ─────────────────────────────────────────────────────────────────────────────
# Helper: cria lançamento a partir do form (reutilizado em /lancamentos e /lancar)
# ─────────────────────────────────────────────────────────────────────────────

def _criar_lancamento_from_form(conn, uid: int) -> bool:
    id_categoria_raw = request.form.get("id_categoria") or None
    sub_id_raw = request.form.get("id_subcategoria") or None
    id_categoria, sub_id = _validar_categoria_subcategoria(conn, uid, id_categoria_raw, sub_id_raw)

    valor_total = _normalizar_valor_por_categoria(conn, id_categoria, _parse_centavos(request.form.get("valor")))
    try:
        parcelas = max(1, min(int(request.form.get("parcelas") or 1), 360))
    except (ValueError, TypeError):
        _log.warning('[lancamentos] Erro silencioso em: parcelas = max(1, min(int(request.form.get(parcela')
        parcelas = 1  # BUG-001 FIX: input não-numérico não lança ValueError
    meio_pagamento = request.form.get("meio_pagamento")
    # FIX-PIX: Normalizar pix_X para conta_X (PIX é débito na conta)
    # BUG-PIX-001 FIX: request.form é ImmutableMultiDict — a tentativa de cópia era dead code.
    # O valor correto já está na variável local `meio_pagamento`. PIX = débito imediato (realizado=SIM por padrão).
    if meio_pagamento and meio_pagamento.startswith("pix_"):
        meio_pagamento = "conta_" + meio_pagamento[4:]
    data_comp = _safe_ymd(request.form.get("data_competencia"))
    if not data_comp:
        flash("Data de competência inválida ou ausente. O lançamento não foi salvo.", "warning")
        return  # BUG-002 FIX: evita IntegrityError por NOT NULL
    descricao = (request.form.get("descricao") or "").strip()
    if not descricao:
        flash("A descrição do lançamento é obrigatória.", "warning")
        return  # BUG-003 FIX: evita lançamentos sem nome
    forn = request.form.get("cliente_fornecedor")
    notas = (request.form.get("notas") or "").strip() or None
    tags = (request.form.get("tags") or "").strip() or None

    periodicidade_recorrencia = (request.form.get("periodicidade_recorrencia") or "").strip().lower()
    compartilhar = 1 if request.form.get("compartilhada") else 0
    if compartilhar:
        casa_id_user = _get_user_casa_id(conn, uid)
        if not casa_id_user:
            compartilhar = 0
            flash("Para marcar como 'Compartilhada', primeiro crie/entre em uma Casa em Preferências.", "warning")

    if parcelas > 1 and not str(meio_pagamento).startswith("cartao_"):
        flash("Parcelamento disponível apenas para cartões de crédito. Lançamento criado como única parcela.", "warning")
        parcelas = 1

    if parcelas > 1 and str(meio_pagamento).startswith("cartao_"):
        grupo = f"PARC-{uuid.uuid4().hex[:10].upper()}"
        total_abs = abs(int(valor_total))
        sinal = -1 if int(valor_total) < 0 else 1
        base = total_abs // parcelas
        resto = total_abs % parcelas

        for i in range(1, parcelas + 1):
            dt = _add_months(data_comp, i - 1)
            desc_parcela = f"{descricao} ({i}/{parcelas})"
            valor_parcela = sinal * int(base + resto if i == parcelas else base)

            _inserir_lancamento(
                conn, uid, int(valor_parcela), desc_parcela, forn,
                int(id_categoria) if id_categoria else None, sub_id,
                meio_pagamento, dt, None, None, "NAO",  # BUG-011 FIX: vencimento não é competência
                compartilhar,
                grupo_parcelas=grupo, parcela_atual=i, parcelas_total=parcelas,
                notas=notas, tags=tags
            )
    else:
        # Lançamentos de cartão de crédito SEMPRE iniciam como pendentes (NAO).
        realizado_val = "NAO" if str(meio_pagamento).startswith("cartao_") else request.form.get("realizado", "SIM")
        _inserir_lancamento(
            conn, uid, int(valor_total), descricao, forn,
            int(id_categoria) if id_categoria else None, sub_id,
            meio_pagamento, data_comp,
            _safe_ymd(request.form.get("vencimento")) if request.form.get("vencimento") else None,
            _safe_ymd(request.form.get("data_pagamento")) if request.form.get("data_pagamento") else None,
            realizado_val,
            compartilhar, parcelas_total=1,
            notas=notas, tags=tags
        )

    # BUG-PARC-001 FIX: Recorrência mensal não deve ser criada para lançamentos parcelados
    # (cada parcela já tem sua própria data; criar um recorrente geraria duplicatas)
    if periodicidade_recorrencia == "mensal" and parcelas == 1:
        try:
            dia_venc = int((data_comp or date.today().isoformat())[-2:])
            conn.execute(
                "INSERT INTO recorrentes (usuario_id, descricao, valor, id_categoria, id_subcategoria, meio_pagamento, dia_vencimento, ativo) VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                (uid, descricao, int(valor_total), int(id_categoria) if id_categoria else None, sub_id, meio_pagamento, max(1, min(dia_venc, 28)))
            )
        except Exception as _e:
            _log.warning("[lancamentos] recorrência mensal não criada uid=%s: %s", uid, _e)

    return True  # BUG-010 / BUG-002 / BUG-003 FIX: retorna True só após inserção real


@bp.route("/lancamentos", methods=["GET", "POST"])
@login_required
def lancamentos():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        if request.method == "POST":
            ok = _criar_lancamento_from_form(conn, uid)
            conn.commit()
            if ok:
                flash("Lançamento registrado com sucesso!", "success")  # BUG-008 FIX
            return redirect(url_for('lancamentos.lancamentos', mes=request.args.get('mes', ''), ano=request.args.get('ano', '')))

        # =========================
        # LISTAGEM (GET)
        # =========================
        mes_raw = (request.args.get("mes") or "").strip()
        ano_raw = (request.args.get("ano") or "").strip()

        # ── NOVO v21: Drill-down JSON para o dashboard ───────────────────
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            cat_nome = (request.args.get("cat_nome") or "").strip()
            mes_json = mes_raw or datetime.now().strftime("%Y-%m")
            where_vis, params_vis, _, _ = _visao_where(conn, uid, alias="l")
            query = (
                f"SELECT l.id, l.data_competencia, l.descricao, l.valor, "
                f"c.nome AS cat_nome "
                f"FROM lancamentos l "
                f"LEFT JOIN categorias c ON c.id = l.id_categoria "
                f"WHERE {where_vis} "
                f"AND strftime('%Y-%m', COALESCE(l.data_pagamento, l.data_competencia)) = ? "
                f"AND l.valor < 0 "
            )
            params_list = list(params_vis) + [mes_json]
            if cat_nome:
                # BUGFIX: O dashboard envia "Sem categoria", então precisamos procurar por NULL e não pela string.
                if cat_nome.lower() == "sem categoria":
                    query += " AND l.id_categoria IS NULL"
                else:
                    query += " AND LOWER(COALESCE(c.nome,'')) = LOWER(?)"
                    params_list.append(cat_nome)
                    
            query += " ORDER BY l.data_competencia DESC LIMIT 50"
            rows = conn.execute(query, params_list).fetchall()
            
            result = [{
                "id": r["id"],
                "data_competencia": r["data_competencia"],
                "descricao": r["descricao"],
                "valor": _centavos_to_reais(r["valor"], 0.0),
                "cat_nome": r["cat_nome"],
            } for r in rows]
            return jsonify({"lancamentos": result})

        if not ano_raw.isdigit():
            ano_raw = datetime.now().strftime("%Y")

        if str(mes_raw).upper() == "ANO":
            periodo_tipo = "ANO"
            mes_ym = ano_raw
            mes_select = "ANO"
        else:
            if re.fullmatch(r"\d{4}-\d{2}", mes_raw):
                periodo_tipo = "MES"
                mes_ym = mes_raw
                mes_select = mes_raw.split("-")[1]
            else:
                if not mes_raw.isdigit():
                    mes_raw = datetime.now().strftime("%m")
                periodo_tipo = "MES"
                mes_select = f"{int(mes_raw):02d}"
                mes_ym = f"{int(ano_raw)}-{int(mes_raw):02d}"

        where_sql, params, modo_casa, casa_id = _visao_where(conn, uid, alias="l")
        query = (
            "SELECT l.*, c.nome AS cat_nome, c.tipo AS cat_tipo, s.nome AS sub_nome "
            "FROM lancamentos l "
            "LEFT JOIN categorias c ON l.id_categoria = c.id "
            "LEFT JOIN subcategorias s ON l.id_subcategoria = s.id "
            f"WHERE {where_sql}"
        )

        scope = (request.args.get("scope") or "").strip().upper()

        if scope != "ALL":
            if periodo_tipo == "ANO":
                query += " AND strftime('%Y', l.data_competencia) = ?"
                params.append(str(ano_raw))
            else:
                query += " AND strftime('%Y-%m', l.data_competencia) = ?"
                params.append(str(mes_ym))

        if request.args.get("busca"):
            query += " AND (l.descricao LIKE ? OR l.cliente_fornecedor LIKE ? OR l.notas LIKE ? OR l.tags LIKE ?)"
            busca_like = f"%{request.args.get('busca')}%"
            params.extend([busca_like, busca_like, busca_like, busca_like])

        if request.args.get("categoria"):
            query += " AND l.id_categoria = ?"
            params.append(request.args.get("categoria"))

        if request.args.get("sub"):
            query += " AND l.id_subcategoria = ?"
            params.append(request.args.get("sub"))

        if request.args.get("sem_categoria"):
            query += " AND l.id_categoria IS NULL"

        if request.args.get("pendentes_vencidos"):
            query += " AND COALESCE(l.realizado,'SIM') = 'NAO' AND COALESCE(l.vencimento, l.data_competencia) < ?"
            params.append(date.today().isoformat())

        if request.args.get("estado"):
            query += " AND COALESCE(l.realizado,'SIM') = ?"
            params.append(request.args.get("estado"))

        if request.args.get("tag"):
            query += " AND l.tags LIKE ?"
            params.append(f"%{request.args.get('tag')}%")

        query += " ORDER BY l.data_competencia DESC, l.id DESC"

        per_page = 100
        try:
            page = max(1, int(request.args.get("page", 1)))
        except (ValueError, TypeError):
            _log.warning('[lancamentos] Erro silencioso em: page = max(1, int(request.args.get(page, 1)))')
            page = 1
        offset = (page - 1) * per_page

        count_base = (
            "SELECT COUNT(*) AS total "
            "FROM lancamentos l "
            "LEFT JOIN categorias c ON l.id_categoria = c.id "
            "LEFT JOIN subcategorias s ON l.id_subcategoria = s.id "
        )
        where_part = query.split(" ORDER BY ")[0].split("WHERE ", 1)[1]
        total_rows_row = conn.execute(count_base + "WHERE " + where_part, params).fetchone()
        total_rows = int(total_rows_row["total"] if total_rows_row else 0)
        total_pages = max(1, (total_rows + per_page - 1) // per_page)

        query += f" LIMIT {per_page} OFFSET {offset}"

        extrato_raw = conn.execute(query, params).fetchall()
        categorias = conn.execute(
            "SELECT * FROM categorias WHERE (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1",
            (uid,),
        ).fetchall()
        contas = [dict(c) for c in conn.execute("SELECT * FROM contas WHERE usuario_id = ?", (uid,)).fetchall()]
        for c in contas:
            c["saldo_inicial"] = _centavos_to_reais(c.get("saldo_inicial"), 0.0)
            c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)

        cartoes = [dict(c) for c in conn.execute("SELECT * FROM cartoes WHERE usuario_id = ?", (uid,)).fetchall()]
        for ca in cartoes:
            ca["limite"] = _centavos_to_reais(ca.get("limite"), 0.0)

        contas_map = {f"conta_{c['id']}": c.get("nome") for c in contas}
        cartoes_map = {f"cartao_{c['id']}": c.get("nome") for c in cartoes}

        cat_filtro_id = request.args.get("categoria", "")
        subs_filtro: list = []
        if cat_filtro_id:
            try:
                subs_filtro = [dict(s) for s in conn.execute(
                    "SELECT id, nome FROM subcategorias WHERE id_categoria = ? AND (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 ORDER BY nome",
                    (int(cat_filtro_id), uid),
                ).fetchall()]
            except Exception:
                _log.warning('[lancamentos] Erro silencioso em: ).fetchall()]')
                subs_filtro = []

        # BUGFIX UX: Separa as tags que estavam vindo aglutinadas por vírgula no banco
        tags_raw = conn.execute(
            "SELECT DISTINCT tags AS t FROM lancamentos WHERE usuario_id = ? AND tags IS NOT NULL AND tags != ''",
            (uid,)
        ).fetchall()
        tags_set = set()
        for r in tags_raw:
            for t in str(r["t"]).split(","):
                ts = t.strip()
                if ts:
                    tags_set.add(ts)
        tags_disponiveis = sorted(list(tags_set))[:50]

        extrato = []
        total_receitas_periodo = 0.0
        total_despesas_periodo = 0.0
        for r in extrato_raw:
            d = dict(r)
            d["valor"] = _centavos_to_reais(d.get("valor"), 0.0)
            if d["valor"] > 0:
                total_receitas_periodo += d["valor"]
            else:
                total_despesas_periodo += abs(d["valor"])
            mp = str(d.get("meio_pagamento") or "")
            if mp.startswith("conta_"):
                d["meio_tipo"] = "Conta"
                d["meio_nome"] = contas_map.get(mp, "Conta")
                d["mes_fatura"] = None
            elif mp.startswith("cartao_"):
                d["meio_tipo"] = "Cartão"
                d["meio_nome"] = cartoes_map.get(mp, "Cartão")
                try:
                    d["mes_fatura"] = d.get("ano_mes_ciclo") or d.get("ano_mes_fatura") or _ym_from_date(d.get("data_competencia") or "")
                except Exception:
                    _log.warning('[lancamentos] Erro silencioso em: d[mes_fatura] = d.get(ano_mes_ciclo) or d.get(ano_')
                    d["mes_fatura"] = None
            elif mp == "pix":
                d["meio_tipo"] = "Pix"
                d["meio_nome"] = "Pix"
                d["mes_fatura"] = None
            else:
                d["meio_tipo"] = "Dinheiro"
                d["meio_nome"] = "Dinheiro"
                d["mes_fatura"] = None
            extrato.append(d)
        saldo_periodo = total_receitas_periodo - total_despesas_periodo

        return render_template(
            "lancamentos.html",
            extrato=extrato,
            categorias=[dict(c) for c in categorias],
            contas=contas,
            cartoes=cartoes,
            periodo_tipo=periodo_tipo,
            mes_select=mes_select,
            ano_filtro=ano_raw,
            mes_ym=mes_ym,
            mes_query=mes_ym,
            cat_filtro=request.args.get("categoria", ""),
            sub_filtro=request.args.get("sub", ""),
            estado_filtro=request.args.get("estado", ""),
            busca_filtro=request.args.get("busca", ""),
            tag_filtro=request.args.get("tag", ""),
            total_receitas_periodo=total_receitas_periodo,
            total_despesas_periodo=total_despesas_periodo,
            saldo_periodo=saldo_periodo,
            page=page,
            total_pages=total_pages,
            total_rows=total_rows,
            per_page=per_page,
            subs_filtro=subs_filtro,
            tags_disponiveis=tags_disponiveis,
            app_version=APP_VERSION,
            only_form=False,
        )


@bp.route("/lancar", methods=["GET", "POST"])
@login_required
def lancar():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        if request.method == "POST":
            ok = _criar_lancamento_from_form(conn, uid)
            conn.commit()
            if ok:
                flash("Lançamento salvo!", "success")
            return redirect(url_for('lancamentos.lancar'))

        categorias = conn.execute(
            "SELECT * FROM categorias WHERE (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1",
            (uid,),
        ).fetchall()

        contas = [dict(c) for c in conn.execute("SELECT * FROM contas WHERE usuario_id = ?", (uid,)).fetchall()]
        for c in contas:
            c["saldo_inicial"] = _centavos_to_reais(c.get("saldo_inicial"), 0.0)
            c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)

        cartoes = [dict(c) for c in conn.execute("SELECT * FROM cartoes WHERE usuario_id = ?", (uid,)).fetchall()]
        for ca in cartoes:
            ca["limite"] = _centavos_to_reais(ca.get("limite"), 0.0)

        # BUGFIX UX: Separa as tags (mesma lógica do extrato para reaproveitamento limpo)
        tags_raw = conn.execute(
            "SELECT DISTINCT tags AS t FROM lancamentos WHERE usuario_id = ? AND tags IS NOT NULL AND tags != ''",
            (uid,)
        ).fetchall()
        tags_set = set()
        for r in tags_raw:
            for t in str(r["t"]).split(","):
                ts = t.strip()
                if ts:
                    tags_set.add(ts)
        tags_disponiveis = sorted(list(tags_set))[:50]

        hoje = datetime.now()
        ano_raw = hoje.strftime("%Y")
        mes_select = hoje.strftime("%m")
        mes_ym = hoje.strftime("%Y-%m")

        return render_template(
            "lancamentos.html",
            extrato=[],
            categorias=[dict(c) for c in categorias],
            contas=contas,
            cartoes=cartoes,
            periodo_tipo="MES",
            mes_select=mes_select,
            ano_filtro=ano_raw,
            mes_ym=mes_ym,
            mes_query=mes_ym,
            cat_filtro="",
            sub_filtro="",
            estado_filtro="",
            busca_filtro="",
            tag_filtro="",
            total_receitas_periodo=0.0,
            total_despesas_periodo=0.0,
            saldo_periodo=0.0,
            page=1,
            total_pages=1,
            total_rows=0,
            per_page=100,
            subs_filtro=[],
            tags_disponiveis=tags_disponiveis,
            app_version=APP_VERSION,
            only_form=True,
        )


@bp.route("/editar_lancamento/<int:id>", methods=["GET", "POST"])
@login_required
def editar_lancamento(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        lanc = conn.execute("SELECT * FROM lancamentos WHERE id = ? AND usuario_id = ?", (id, uid)).fetchone()

        if not lanc:
            _, __, modo_casa, casa_id = _visao_where(conn, uid)
            if modo_casa and casa_id:
                other = conn.execute(
                    "SELECT usuario_id FROM lancamentos WHERE id = ? AND compartilhada = 1 AND casa_id = ?",
                    (id, casa_id)
                ).fetchone()
                if other:
                    flash("Este lançamento é compartilhado, mas só o dono pode editar.", "warning")
            return redirect(url_for("lancamentos.lancamentos"))

        if request.method == "POST":
            id_categoria_raw = request.form.get("id_categoria") or None
            sub_id_raw = request.form.get("id_subcategoria") or None
            id_categoria, sub_id_novo = _validar_categoria_subcategoria(conn, uid, id_categoria_raw, sub_id_raw)

            valor_novo = _normalizar_valor_por_categoria(conn, id_categoria, _parse_centavos(request.form.get("valor")))
            descricao_nova = (request.form.get("descricao") or "").strip()
            # BUG-EDIT-001 FIX: Validações ausentes na edição (presentes na criação mas não na edição)
            if not descricao_nova:
                flash("A descrição do lançamento é obrigatória.", "warning")
                return redirect(url_for("lancamentos.lancamentos"))
            data_comp_nova_raw = _safe_ymd(request.form.get("data_competencia"))
            if not data_comp_nova_raw:
                flash("Data de competência inválida ou ausente.", "warning")
                return redirect(url_for("lancamentos.lancamentos"))
            forn_novo = request.form.get("cliente_fornecedor")
            meio_novo = request.form.get("meio_pagamento")
            data_comp_nova = data_comp_nova_raw  # BUG-EDIT-001 FIX: reutiliza valor já validado
            venc_novo = _safe_ymd(request.form.get("vencimento")) if request.form.get("vencimento") else None
            pag_novo = _safe_ymd(request.form.get("data_pagamento")) if request.form.get("data_pagamento") else None
            realizado_novo = request.form.get("realizado", "SIM")
            notas_nova = (request.form.get("notas") or "").strip() or None
            tags_nova = (request.form.get("tags") or "").strip() or None

            compartilhar_novo = 1 if request.form.get("compartilhada") else 0
            casa_id_user = _get_user_casa_id(conn, uid)
            casa_id_nova = casa_id_user if (compartilhar_novo and casa_id_user) else None
            if compartilhar_novo and not casa_id_user:
                compartilhar_novo = 0
                casa_id_nova = None
                flash("Para marcar como 'Compartilhada', primeiro crie/entre em uma Casa em Preferências.", "warning")

            ano_mes_fatura = None
            ano_mes_ciclo = None
            cartao_id = _cartao_id_from_meio(meio_novo)
            if cartao_id:
                c = conn.execute(
                    "SELECT dia_fechamento, dia_vencimento FROM cartoes WHERE id = ? AND usuario_id = ?",
                    (cartao_id, uid)
                ).fetchone()
                if c:
                    dcomp = _safe_ymd(data_comp_nova)
                    ano_mes_fatura = _calcular_ano_mes_fatura(dcomp, int(c["dia_fechamento"] or 1), int(c["dia_vencimento"] or 10))
                    ano_mes_ciclo = _calcular_ano_mes_ciclo(dcomp, int(c["dia_fechamento"] or 1))
                else:
                    ano_mes_fatura = _ym_from_date(data_comp_nova)
                    ano_mes_ciclo = _ym_from_date(data_comp_nova)

            _ajustar_saldo_por_edicao_lancamento(conn, uid, lanc, meio_novo, int(valor_novo), realizado_novo)

            conn.execute(
                """
                UPDATE lancamentos
                   SET valor = ?,
                       descricao = ?,
                       cliente_fornecedor = ?,
                       id_categoria = ?,
                       id_subcategoria = ?,
                       meio_pagamento = ?,
                       ano_mes_fatura = ?,
                       ano_mes_ciclo = ?,
                       data_competencia = ?,
                       vencimento = ?,
                       data_pagamento = ?,
                       realizado = ?,
                       compartilhada = ?,
                       casa_id = ?,
                       notas = ?,
                       tags = ?
                 WHERE id = ? AND usuario_id = ?
                """,
                (
                    int(valor_novo), descricao_nova, forn_novo,
                    int(id_categoria) if id_categoria else None, sub_id_novo,
                    meio_novo, ano_mes_fatura, ano_mes_ciclo,
                    data_comp_nova, venc_novo, pag_novo,
                    realizado_novo, int(compartilhar_novo), casa_id_nova,
                    notas_nova, tags_nova,
                    int(id), uid
                )
            )
            conn.commit()
            flash("Lançamento atualizado.", "success")
            return redirect(url_for("lancamentos.lancamentos"))

        categorias = conn.execute("SELECT * FROM categorias WHERE (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1", (uid,)).fetchall()
        contas = [dict(c) for c in conn.execute("SELECT * FROM contas WHERE usuario_id = ?", (uid,)).fetchall()]
        for c in contas:
            c["saldo_inicial"] = _centavos_to_reais(c.get("saldo_inicial"), 0.0)
            c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)

        cartoes = [dict(c) for c in conn.execute("SELECT * FROM cartoes WHERE usuario_id = ?", (uid,)).fetchall()]
        for ca in cartoes:
            ca["limite"] = _centavos_to_reais(ca.get("limite"), 0.0)

        lanc_view = dict(lanc)
        # BUGFIX UX: Se for uma despesa, exibir na edição o valor absoluto (positivo),
        # evitando que o usuário precise lidar com hífens (-50,00) que bagunçam o input.
        lanc_view["valor"] = abs(_centavos_to_reais(lanc_view.get("valor"), 0.0))

        return render_template(
            "editar_lancamento.html",
            lanc=lanc_view,
            categorias=[dict(c) for c in categorias],
            contas=contas,
            cartoes=cartoes
        )


@bp.route("/deletar_lancamento/<int:id>", methods=["POST"])
@login_required
def deletar_lancamento(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        lanc = conn.execute("SELECT * FROM lancamentos WHERE id = ? AND usuario_id = ?", (id, uid)).fetchone()
        if not lanc:
            flash("Lançamento não encontrado.", "warning")
            return redirect(url_for("lancamentos.lancamentos"))

        meio = str(lanc["meio_pagamento"] or "")
        valor = int(lanc["valor"] or 0)

        # FIX-REV-001: Estornar saldo em conta direta (lançamento já realizado)
        if meio.startswith("conta_") and str(lanc["realizado"] or "SIM").upper() == "SIM":
            try:
                conta_id = int(meio.split("_")[1])
                _ajustar_saldo_conta(conn, conta_id, -int(valor), uid)
            except Exception as _e:
                _log.error("[lancamentos] Falha ao estornar saldo ao deletar lancamento id=%s conta=%s: %s", id, meio, _e)

        # FIX-REV-002 (Alta Prioridade): Estornar saldo de conta quando fatura do cartão já foi PAGA.
        # Ao deletar um lançamento de cartão pertencente a uma fatura paga, o valor já debitado
        # da conta de pagamento deve ser estornado — caso contrário o saldo fica incorreto.
        elif meio.startswith("cartao_"):
            try:
                cartao_id = int(meio.split("_")[1])
                # Determina o mês-fatura deste lançamento
                ano_mes_lanc = conn.execute(
                    "SELECT COALESCE(ano_mes_ciclo, ano_mes_fatura, strftime(\'%Y-%m\', data_competencia)) AS ym "                    "FROM lancamentos WHERE id = ? AND usuario_id = ?",
                    (id, uid)
                ).fetchone()
                if ano_mes_lanc and ano_mes_lanc["ym"]:
                    pf = conn.execute(
                        "SELECT conta_id FROM pagamentos_fatura "                        "WHERE cartao_id = ? AND ano_mes = ? AND usuario_id = ?",
                        (cartao_id, ano_mes_lanc["ym"], uid)
                    ).fetchone()
                    if pf and pf["conta_id"]:
                        # Estorna o valor deste lançamento da conta que pagou a fatura.
                        # Se valor < 0 (despesa), -valor é positivo → devolve dinheiro à conta.
                        # Se valor > 0 (reembolso), -valor é negativo → desconta da conta.
                        _ajustar_saldo_conta(conn, int(pf["conta_id"]), -int(valor), uid)
                        _log.info(
                            "[lancamentos] FIX-REV-002: estorno de fatura paga — lanc_id=%s cartao=%s mes=%s conta=%s valor_centavos=%s",
                            id, cartao_id, ano_mes_lanc["ym"], pf["conta_id"], valor
                        )
            except Exception as _e:
                _log.error("[lancamentos] FIX-REV-002: falha ao estornar fatura paga lanc_id=%s: %s", id, _e)

        conn.execute("DELETE FROM lancamentos WHERE id = ? AND usuario_id = ?", (id, uid))
        conn.commit()
        flash("Lançamento excluído com sucesso.", "success")

    return redirect(url_for(
        "lancamentos.lancamentos",
        mes=request.args.get("mes", ""),
        ano=request.args.get("ano", ""),
        categoria=request.args.get("categoria", ""),
        sub=request.args.get("sub", ""),
        estado=request.args.get("estado", ""),
        sem_categoria=request.args.get("sem_categoria", ""),
        pendentes_vencidos=request.args.get("pendentes_vencidos", ""),
    ))


# =============================================================================
# DUPLICAR LANÇAMENTO
# =============================================================================

@bp.route("/duplicar_lancamento/<int:id>", methods=["POST"])
@login_required
def duplicar_lancamento(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        lanc = conn.execute("SELECT * FROM lancamentos WHERE id = ? AND usuario_id = ?", (id, uid)).fetchone()
        if not lanc:
            flash("Lançamento não encontrado.", "warning")
            return redirect(url_for("lancamentos.lancamentos"))

        hoje = date.today().strftime("%Y-%m-%d")
        _inserir_lancamento(
            conn, uid,
            int(lanc["valor"]),
            f"{lanc['descricao']} (cópia)",
            lanc["cliente_fornecedor"],
            lanc["id_categoria"],
            lanc["id_subcategoria"],
            lanc["meio_pagamento"],
            hoje,
            None, None,
            "NAO",
            0,
            parcelas_total=1,
            notas=lanc["notas"] if "notas" in lanc.keys() else None,
            tags=lanc["tags"] if "tags" in lanc.keys() else None,
        )
        conn.commit()
        flash("Lançamento duplicado com sucesso.", "success")

    return redirect(url_for(
        "lancamentos.lancamentos",
        mes=request.args.get("mes", ""),
        ano=request.args.get("ano", ""),
    ))


# =============================================================================
# MARCAR COMO PAGO RÁPIDO
# =============================================================================

@bp.route("/pagar_lancamento/<int:id>", methods=["POST"])
@login_required
def pagar_lancamento(id: int):
    """Marca lançamento como pago/recebido com a data de hoje."""
    uid = int(current_user.id)
    with get_db_connection() as conn:
        lanc = conn.execute("SELECT * FROM lancamentos WHERE id = ? AND usuario_id = ?", (id, uid)).fetchone()
        if not lanc:
            flash("Lançamento não encontrado.", "warning")
            return redirect(url_for("lancamentos.lancamentos"))

        hoje = date.today().strftime("%Y-%m-%d")
        meio = str(lanc["meio_pagamento"] or "")
        if meio.startswith("conta_") and str(lanc["realizado"] or "SIM").upper() == "NAO":
            try:
                conta_id = int(meio.split("_")[1])
                _ajustar_saldo_conta(conn, conta_id, int(lanc["valor"] or 0), uid)
            except Exception as _e:
                _log.error("[lancamentos] Falha ao ajustar saldo ao pagar lancamento id=%s conta=%s: %s", id, meio, _e)

        conn.execute(
            "UPDATE lancamentos SET realizado = 'SIM', data_pagamento = ? WHERE id = ? AND usuario_id = ?",
            (hoje, id, uid)
        )
        conn.commit()
        flash("Lançamento marcado como pago.", "success")

    return redirect(url_for(
        "lancamentos.lancamentos",
        mes=request.args.get("mes", ""),
        ano=request.args.get("ano", ""),
    ))


# =============================================================================
# MARCAR MÚLTIPLOS PENDENTES COMO PAGOS (batch)
# =============================================================================

@bp.route("/pagar_pendentes_lote", methods=["POST"])
@login_required
def pagar_pendentes_lote():
    """Marca múltiplos lançamentos pendentes como pagos de uma só vez."""
    uid = int(current_user.id)
    ids_raw = request.form.getlist("ids")
    if not ids_raw:
        flash("Nenhum lançamento selecionado.", "warning")
        return redirect(url_for("lancamentos.lancamentos", mes=request.args.get("mes", "")))

    hoje = date.today().strftime("%Y-%m-%d")
    pagos = 0
    with get_db_connection() as conn:
        for id_str in ids_raw:
            try:
                lid = int(id_str)
            except (ValueError, TypeError):
                _log.warning('[lancamentos] Erro silencioso em: lid = int(id_str)')
                continue
            lanc = conn.execute("SELECT * FROM lancamentos WHERE id = ? AND usuario_id = ?", (lid, uid)).fetchone()
            if not lanc:
                continue
            if str(lanc["realizado"] or "SIM").upper() == "SIM":
                continue
            meio = str(lanc["meio_pagamento"] or "")
            if meio.startswith("conta_"):
                try:
                    conta_id = int(meio.split("_")[1])
                    _ajustar_saldo_conta(conn, conta_id, int(lanc["valor"] or 0), uid)
                except Exception as _e:
                    _log.error("[lancamentos] Falha ao ajustar saldo no lote lid=%s conta=%s: %s", lid, meio, _e)
            conn.execute(
                "UPDATE lancamentos SET realizado = 'SIM', data_pagamento = ? WHERE id = ? AND usuario_id = ?",
                (hoje, lid, uid)
            )
            pagos += 1
        conn.commit()

    flash(f"{pagos} lançamento(s) marcado(s) como pago(s).", "success")
    return redirect(url_for(
        "lancamentos.lancamentos",
        mes=request.args.get("mes", ""),
        ano=request.args.get("ano", ""),
    ))