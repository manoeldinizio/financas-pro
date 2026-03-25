from __future__ import annotations

import logging
import re
import uuid
from urllib.parse import urlencode

_log = logging.getLogger(__name__)

from datetime import datetime, date, timedelta, timezone

from flask import Blueprint, flash, jsonify, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required

from database import get_db_connection, ensure_defensive_schema_compatibility, registrar_fallback_colunas
from settings import APP_VERSION
from common import (
    _fetch_categorias_visiveis,
    _get_user_casa_id,
    _visao_where,
    _validar_categoria_subcategoria,
    _inserir_lancamento,
    _ajustar_saldo_por_edicao_lancamento,
    registrar_auditoria,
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
from flow_utils import normalizar_meio_pagamento, criar_recorrencia, dia_referencia_para_recorrencia
from implantacao_snapshots import table_cols

bp = Blueprint("lancamentos", __name__)



def _expr_lanc(alias: str, cols: set[str], col: str, fallback: str) -> str:
    return f"{alias}.{col}" if col in cols else fallback


def _ensure_lancamentos_runtime(conn, contexto: str) -> set[str]:
    cols_before = table_cols(conn, 'lancamentos', contexto=f'{contexto}:pre')
    required = [
        "cliente_fornecedor", "notas", "tags", "realizado", "vencimento",
        "data_pagamento", "ano_mes_fatura", "ano_mes_ciclo", "recorrente",
        "compartilhada", "casa_id", "parcelas", "grupo_parcelas",
        "parcela_atual", "parcelas_total", "fingerprint", "periodicidade",
    ]
    missing = [c for c in required if c not in cols_before]
    if missing:
        registrar_fallback_colunas(contexto, 'lancamentos', missing, level='warning')
    ensure_defensive_schema_compatibility(conn)
    return table_cols(conn, 'lancamentos', contexto=contexto)


def _list_redirect_args() -> dict:
    return {
        "mes": request.args.get("mes", ""),
        "ano": request.args.get("ano", ""),
        "categoria": request.args.get("categoria", ""),
        "sub": request.args.get("sub", ""),
        "estado": request.args.get("estado", ""),
        "tag": request.args.get("tag", ""),
        "scope": request.args.get("scope", ""),
        "busca": request.args.get("busca", ""),
        "natureza": request.args.get("natureza", ""),
        "meio": request.args.get("meio", ""),
        "recorrencia": request.args.get("recorrencia", ""),
        "debito_auto": request.args.get("debito_auto", ""),
        "sem_categoria": request.args.get("sem_categoria", ""),
        "pendentes_vencidos": request.args.get("pendentes_vencidos", ""),
        "per_page": request.args.get("per_page", ""),
    }


def _store_undo(action: str, label: str, payload: dict) -> None:
    session["undo_last_action"] = {
        "action": action,
        "label": label,
        "payload": payload or {},
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    session.modified = True


def _serialize_lancamento(row) -> dict | None:
    if not row:
        return None
    return {k: row[k] for k in row.keys()}


def _detectar_lancamento_duplicado(conn, uid: int, valor_centavos: int, descricao: str, meio_pagamento: str, data_comp: str):
    try:
        return conn.execute(
            """SELECT id, descricao, data_competencia
               FROM lancamentos
               WHERE usuario_id = ?
                 AND valor = ?
                 AND COALESCE(meio_pagamento,'') = ?
                 AND COALESCE(data_competencia,'') = ?
                 AND LOWER(TRIM(COALESCE(descricao,''))) = LOWER(TRIM(?))
               ORDER BY id DESC
               LIMIT 1""",
            (uid, int(valor_centavos or 0), meio_pagamento or "", data_comp or "", descricao or ""),
        ).fetchone()
    except Exception as _e:
        _log.warning("[lancamentos] detectar duplicado uid=%s: %s", uid, _e)
        return None


def _estornar_efeito_exclusao(conn, uid: int, lanc) -> None:
    lanc_cols = _ensure_lancamentos_runtime(conn, "lancamentos:_estornar_efeito_exclusao")
    meio = str(lanc["meio_pagamento"] or "")
    valor = int(lanc["valor"] or 0)

    if meio.startswith("conta_") and str(lanc["realizado"] or "SIM").upper() == "SIM":
        try:
            conta_id = int(meio.split("_")[1])
            _ajustar_saldo_conta(conn, conta_id, -int(valor), uid)
        except Exception as _e:
            _log.error("[lancamentos] Falha ao estornar saldo ao excluir lancamento conta=%s: %s", meio, _e)
    elif meio.startswith("cartao_"):
        try:
            cartao_id = int(meio.split("_")[1])
            # PATCH-v5: _expr_lanc com alias vazio gerava '.col' (syntax error SQL)
            ano_mes_expr = ("ano_mes_ciclo" if "ano_mes_ciclo" in lanc_cols else ("ano_mes_fatura" if "ano_mes_fatura" in lanc_cols else "strftime('%Y-%m', data_competencia)"))
            ano_mes_lanc = conn.execute(
                f"SELECT COALESCE({ano_mes_expr}, strftime('%Y-%m', data_competencia)) AS ym FROM lancamentos WHERE id = ? AND usuario_id = ?",
                (int(lanc["id"]), uid),
            ).fetchone()
            if ano_mes_lanc and ano_mes_lanc["ym"]:
                pf = conn.execute(
                    "SELECT conta_id FROM pagamentos_fatura WHERE cartao_id = ? AND ano_mes = ? AND usuario_id = ?",
                    (cartao_id, ano_mes_lanc["ym"], uid),
                ).fetchone()
                if pf and pf["conta_id"]:
                    _ajustar_saldo_conta(conn, int(pf["conta_id"]), -int(valor), uid)
        except Exception as _e:
            _log.error("[lancamentos] Falha ao estornar fatura paga ao excluir: %s", _e)


def _reaplicar_efeito_restauracao(conn, uid: int, data: dict) -> None:
    meio = str(data.get("meio_pagamento") or "")
    valor = int(data.get("valor") or 0)
    if meio.startswith("conta_") and str(data.get("realizado") or "SIM").upper() == "SIM":
        try:
            conta_id = int(meio.split("_")[1])
            _ajustar_saldo_conta(conn, conta_id, int(valor), uid)
        except Exception as _e:
            _log.error("[lancamentos] Falha ao reaplicar saldo ao restaurar: %s", _e)
    elif meio.startswith("cartao_"):
        try:
            cartao_id = int(meio.split("_")[1])
            ym = data.get("ano_mes_ciclo") or data.get("ano_mes_fatura") or (str(data.get("data_competencia") or "")[:7])
            if ym:
                pf = conn.execute(
                    "SELECT conta_id FROM pagamentos_fatura WHERE cartao_id = ? AND ano_mes = ? AND usuario_id = ?",
                    (cartao_id, ym, uid),
                ).fetchone()
                if pf and pf["conta_id"]:
                    _ajustar_saldo_conta(conn, int(pf["conta_id"]), int(valor), uid)
        except Exception as _e:
            _log.error("[lancamentos] Falha ao reaplicar fatura paga restaurada: %s", _e)


def _restaurar_lancamento(conn, uid: int, data: dict) -> int | None:
    _ensure_lancamentos_runtime(conn, "lancamentos:_restaurar_lancamento")
    if not data:
        return None
    cols_db = table_cols(conn, 'lancamentos', contexto='lancamentos:_restaurar_lancamento:cols')
    dados = {k: v for k, v in dict(data).items() if k in cols_db}
    if not dados:
        return None

    cols = list(dados.keys())
    try:
        placeholders = ",".join(["?"] * len(cols))
        conn.execute(
            f"INSERT INTO lancamentos ({','.join(cols)}) VALUES ({placeholders})",
            [dados[c] for c in cols],
        )
    except Exception:
        if "id" in dados:
            cols = [c for c in cols if c != "id"]
            placeholders = ",".join(["?"] * len(cols))
            conn.execute(
                f"INSERT INTO lancamentos ({','.join(cols)}) VALUES ({placeholders})",
                [dados[c] for c in cols],
            )
    _reaplicar_efeito_restauracao(conn, uid, dados)
    row = conn.execute(
        "SELECT id FROM lancamentos WHERE usuario_id = ? ORDER BY id DESC LIMIT 1",
        (uid,),
    ).fetchone()
    return int(row["id"]) if row else None


# ─────────────────────────────────────────────────────────────────────────────
# Helper: cria lançamento a partir do form (reutilizado em /lancamentos e /lancar)
# ─────────────────────────────────────────────────────────────────────────────

def _criar_lancamento_from_form(conn, uid: int) -> dict:
    _ensure_lancamentos_runtime(conn, "lancamentos:_criar_lancamento_from_form")
    id_categoria_raw = request.form.get("id_categoria") or None
    sub_id_raw = request.form.get("id_subcategoria") or None
    id_categoria, sub_id = _validar_categoria_subcategoria(conn, uid, id_categoria_raw, sub_id_raw)

    valor_total = _normalizar_valor_por_categoria(conn, id_categoria, _parse_centavos(request.form.get("valor")))
    try:
        parcelas = max(1, min(int(request.form.get("parcelas") or 1), 360))
    except (ValueError, TypeError):
        _log.warning('[lancamentos] Erro silencioso em: parcelas = max(1, min(int(request.form.get(parcela')
        parcelas = 1
    meio_pagamento = normalizar_meio_pagamento(request.form.get("meio_pagamento"))
    natureza_valor = (request.form.get("natureza_valor") or "").strip().lower()
    cat_tipo_row = conn.execute("SELECT tipo FROM categorias WHERE id = ?", (id_categoria,)).fetchone() if id_categoria else None
    categoria_tipo = (cat_tipo_row["tipo"] if cat_tipo_row else "") or ""
    is_receita = categoria_tipo == "Receita" or (not categoria_tipo and natureza_valor == "receita")
    data_comp = _safe_ymd(request.form.get("data_competencia"))
    if not data_comp:
        flash("Data de competência inválida ou ausente. O lançamento não foi salvo.", "warning")
        return {"ok": False}

    descricao = (request.form.get("descricao") or "").strip()
    if not descricao:
        flash("A descrição do lançamento é obrigatória.", "warning")
        return {"ok": False}

    forn = request.form.get("cliente_fornecedor")
    notas = (request.form.get("notas") or "").strip() or None
    tags = (request.form.get("tags") or "").strip() or None

    periodicidade_recorrencia = (request.form.get("periodicidade_recorrencia") or "").strip().lower()
    debito_automatico = 1 if request.form.get("debito_automatico") else 0
    compartilhar = 1 if request.form.get("compartilhada") else 0
    if compartilhar:
        casa_id_user = _get_user_casa_id(conn, uid)
        if not casa_id_user:
            compartilhar = 0
            flash("Para marcar como 'Compartilhada', primeiro crie/entre em uma Casa em Preferências.", "warning")

    if is_receita and str(meio_pagamento).startswith("cartao_"):
        flash("Receitas devem entrar em dinheiro, conta ou Pix por conta.", "warning")
        return {"ok": False}

    if is_receita and parcelas > 1:
        flash("Receitas não podem ser lançadas como parceladas.", "warning")
        return {"ok": False}

    if parcelas > 1 and not str(meio_pagamento).startswith("cartao_"):
        flash("Para lançar parcelado, selecione um cartão de crédito.", "warning")
        return {"ok": False}

    if parcelas == 1 and not request.form.get("ignorar_duplicidade"):
        duplicado = _detectar_lancamento_duplicado(conn, uid, int(valor_total or 0), descricao, meio_pagamento, data_comp)
        if duplicado:
            flash("Possível duplicidade detectada. Revise o lançamento já existente antes de criar outro igual.", "warning")
            return {"ok": False, "duplicate_id": int(duplicado["id"])}

    created_ids = []
    ultimo_lanc_id = None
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

            ultimo_lanc_id = _inserir_lancamento(
                conn, uid, int(valor_parcela), desc_parcela, forn,
                int(id_categoria) if id_categoria else None, sub_id,
                meio_pagamento, dt, None, None, "NAO",
                compartilhar,
                grupo_parcelas=grupo, parcela_atual=i, parcelas_total=parcelas,
                notas=notas, tags=tags
            )
            created_ids.append(int(ultimo_lanc_id))
    else:
        realizado_val = "NAO" if str(meio_pagamento).startswith("cartao_") else request.form.get("realizado", "SIM")
        ultimo_lanc_id = _inserir_lancamento(
            conn, uid, int(valor_total), descricao, forn,
            int(id_categoria) if id_categoria else None, sub_id,
            meio_pagamento, data_comp,
            None if str(meio_pagamento).startswith("cartao_") else (_safe_ymd(request.form.get("vencimento")) if request.form.get("vencimento") else None),
            _safe_ymd(request.form.get("data_pagamento")) if request.form.get("data_pagamento") else None,
            realizado_val,
            compartilhar, parcelas_total=1,
            notas=notas, tags=tags
        )
        created_ids.append(int(ultimo_lanc_id))

    rec_id = None
    if ultimo_lanc_id and periodicidade_recorrencia in {"mensal", "semanal", "anual"} and parcelas == 1:
        try:
            dia_venc, dia_semana, mes_vencimento = dia_referencia_para_recorrencia(data_comp, periodicidade_recorrencia)
            rec_id = criar_recorrencia(
                conn,
                uid,
                descricao=descricao,
                valor_centavos=int(valor_total),
                id_categoria=int(id_categoria) if id_categoria else None,
                id_subcategoria=sub_id,
                meio_pagamento=meio_pagamento,
                dia_vencimento=dia_venc,
                frequencia=periodicidade_recorrencia,
                debito_automatico=debito_automatico,
                dia_semana=dia_semana,
                mes_vencimento=mes_vencimento,
            )
            conn.execute(
                "UPDATE lancamentos SET recorrente=1, periodicidade=? WHERE id=? AND usuario_id=?",
                (periodicidade_recorrencia, ultimo_lanc_id, uid),
            )
            if debito_automatico and not str(meio_pagamento).startswith("cartao_"):
                conn.execute(
                    "UPDATE lancamentos SET tags=TRIM(COALESCE(tags,'') || CASE WHEN COALESCE(tags,'')='' THEN 'débito automático' ELSE ', débito automático' END, ', ') WHERE id=? AND usuario_id=?",
                    (ultimo_lanc_id, uid),
                )
        except Exception as _e:
            _log.warning("[lancamentos] recorrência não criada uid=%s: %s", uid, _e)

    return {
        "ok": True,
        "created_ids": created_ids,
        "last_id": int(ultimo_lanc_id) if ultimo_lanc_id else None,
        "recorrencia_id": int(rec_id) if rec_id else None,
    }


@bp.route("/lancamentos", methods=["GET", "POST"])
@login_required
def lancamentos():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _ensure_lancamentos_runtime(conn, "lancamentos:lancamentos")
        if request.method == "POST":
            result = _criar_lancamento_from_form(conn, uid)
            conn.commit()
            if result.get("ok"):
                ids = [int(i) for i in result.get("created_ids") or []]
                if ids:
                    _store_undo("create_lancamentos", "Inclusão concluída. Você pode desfazer esta criação.", {"ids": ids})
                    registrar_auditoria(conn, uid, "lancamentos_criados", "lancamentos", ids[-1], f"qtd={len(ids)}", request=request)
                    conn.commit()
                flash("Lançamento registrado com sucesso!", "success")
                args = _list_redirect_args()
                if result.get("last_id"):
                    args["highlight"] = str(result.get("last_id"))
                return redirect(url_for('lancamentos.lancamentos', **args))
            if result.get("duplicate_id"):
                args = _list_redirect_args()
                args.update({"scope": "ALL", "highlight": str(result["duplicate_id"])})
                return redirect(url_for('lancamentos.lancamentos', **args))
            return redirect(url_for('lancamentos.lancamentos', **_list_redirect_args()))

        # =========================
        # LISTAGEM (GET)
        # =========================
        mes_raw = (request.args.get("mes") or "").strip()
        ano_raw = (request.args.get("ano") or "").strip()

        lanc_cols = _ensure_lancamentos_runtime(conn, "lancamentos:listagem")
        expr_realizado = _expr_lanc("l", lanc_cols, "realizado", "'SIM'")
        expr_data_pag = _expr_lanc("l", lanc_cols, "data_pagamento", "NULL")
        expr_cliente = _expr_lanc("l", lanc_cols, "cliente_fornecedor", "''")
        expr_notas = _expr_lanc("l", lanc_cols, "notas", "''")
        expr_tags = _expr_lanc("l", lanc_cols, "tags", "''")
        expr_recorrente = _expr_lanc("l", lanc_cols, "recorrente", "0")
        expr_vencimento = _expr_lanc("l", lanc_cols, "vencimento", "l.data_competencia")
        expr_ano_mes_fatura = _expr_lanc("l", lanc_cols, "ano_mes_fatura", "strftime('%Y-%m', l.data_competencia)")
        expr_ano_mes_ciclo = _expr_lanc("l", lanc_cols, "ano_mes_ciclo", expr_ano_mes_fatura)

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
                f"AND strftime('%Y-%m', COALESCE({expr_data_pag}, l.data_competencia)) = ? "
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
        join_meio = (
            " LEFT JOIN contas ct ON ((l.meio_pagamento LIKE 'conta_%' OR l.meio_pagamento LIKE 'pix_%') "
            " AND CAST(substr(l.meio_pagamento, instr(l.meio_pagamento, '_') + 1) AS INTEGER) = ct.id) "
            " LEFT JOIN cartoes cr ON (l.meio_pagamento LIKE 'cartao_%' "
            " AND CAST(substr(l.meio_pagamento, instr(l.meio_pagamento, '_') + 1) AS INTEGER) = cr.id) "
        )
        query = (
            "SELECT l.*, c.nome AS cat_nome, c.tipo AS cat_tipo, s.nome AS sub_nome, ct.nome AS conta_nome_busca, cr.nome AS cartao_nome_busca "
            "FROM lancamentos l "
            "LEFT JOIN categorias c ON l.id_categoria = c.id "
            "LEFT JOIN subcategorias s ON l.id_subcategoria = s.id "
            + join_meio +
            f"WHERE {where_sql}"
        )

        scope = (request.args.get("scope") or "").strip().upper()
        busca_txt = (request.args.get("busca") or "").strip()
        natureza_filtro = (request.args.get("natureza") or "").strip().lower()
        meio_filtro = (request.args.get("meio") or "").strip()
        recorrencia_filtro = (request.args.get("recorrencia") or "").strip().upper()
        debito_auto_filtro = (request.args.get("debito_auto") or "").strip()

        if scope != "ALL":
            if periodo_tipo == "ANO":
                query += " AND strftime('%Y', l.data_competencia) = ?"
                params.append(str(ano_raw))
            else:
                query += " AND strftime('%Y-%m', l.data_competencia) = ?"
                params.append(str(mes_ym))

        if busca_txt:
            busca_like = f"%{busca_txt}%"
            busca_clauses = [
                "l.descricao LIKE ?",
                f"COALESCE({expr_cliente},'') LIKE ?",
                f"COALESCE({expr_notas},'') LIKE ?",
                f"COALESCE({expr_tags},'') LIKE ?",
                "COALESCE(c.nome,'') LIKE ?",
                "COALESCE(s.nome,'') LIKE ?",
                "COALESCE(ct.nome,'') LIKE ?",
                "COALESCE(cr.nome,'') LIKE ?",
            ]
            busca_params = [busca_like, busca_like, busca_like, busca_like, busca_like, busca_like, busca_like, busca_like]
            try:
                busca_cent = _parse_centavos(busca_txt)
                if busca_cent:
                    busca_clauses.append("ABS(COALESCE(l.valor,0)) = ?")
                    busca_params.append(abs(int(busca_cent)))
            except Exception:
                pass
            query += " AND (" + " OR ".join(busca_clauses) + ")"
            params.extend(busca_params)

        if request.args.get("categoria"):
            query += " AND l.id_categoria = ?"
            params.append(request.args.get("categoria"))

        if request.args.get("sub"):
            query += " AND l.id_subcategoria = ?"
            params.append(request.args.get("sub"))

        if natureza_filtro == "entrada":
            query += " AND l.valor > 0"
        elif natureza_filtro == "saida":
            query += " AND l.valor < 0"

        if meio_filtro:
            if meio_filtro in {"conta", "cartao", "pix", "dinheiro"}:
                if meio_filtro == "conta":
                    query += " AND l.meio_pagamento LIKE 'conta_%'"
                elif meio_filtro == "cartao":
                    query += " AND l.meio_pagamento LIKE 'cartao_%'"
                elif meio_filtro == "pix":
                    query += " AND (l.meio_pagamento LIKE 'pix_%' OR l.meio_pagamento = 'pix')"
                elif meio_filtro == "dinheiro":
                    query += " AND COALESCE(l.meio_pagamento,'') = 'dinheiro'"
            else:
                query += " AND COALESCE(l.meio_pagamento,'') = ?"
                params.append(meio_filtro)

        if recorrencia_filtro == "SIM":
            query += f" AND COALESCE({expr_recorrente},0) = 1"
        elif recorrencia_filtro == "NAO":
            query += f" AND COALESCE({expr_recorrente},0) = 0"

        if debito_auto_filtro == "1":
            query += f" AND (LOWER(COALESCE({expr_tags},'')) LIKE '%débito automático%' OR LOWER(COALESCE({expr_tags},'')) LIKE '%debito automatico%')"

        if request.args.get("sem_categoria"):
            query += " AND l.id_categoria IS NULL"

        if request.args.get("pendentes_vencidos"):
            query += f" AND COALESCE({expr_realizado},'SIM') = 'NAO' AND COALESCE({expr_vencimento}, l.data_competencia) < ?"
            params.append(date.today().isoformat())

        if request.args.get("estado"):
            query += f" AND COALESCE({expr_realizado},'SIM') = ?"
            params.append(request.args.get("estado"))

        if request.args.get("tag"):
            query += f" AND COALESCE({expr_tags},'') LIKE ?"
            params.append(f"%{request.args.get('tag')}%")

        query += " ORDER BY l.data_competencia DESC, l.id DESC"

        try:
            per_page = int(request.args.get("per_page", 100))
        except (ValueError, TypeError):
            per_page = 100
        if per_page not in (50, 100, 200, 500):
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
            + join_meio
        )
        where_part = query.split(" ORDER BY ")[0].split("WHERE ", 1)[1]
        total_rows_row = conn.execute(count_base + "WHERE " + where_part, params).fetchone()
        total_rows = int(total_rows_row["total"] if total_rows_row else 0)
        total_pages = max(1, (total_rows + per_page - 1) // per_page)
        if page > total_pages:
            page = total_pages
            offset = (page - 1) * per_page

        query += f" LIMIT {per_page} OFFSET {offset}"

        extrato_raw = conn.execute(query, params).fetchall()
        categorias = _fetch_categorias_visiveis(conn, uid)
        contas = [dict(c) for c in conn.execute("SELECT * FROM contas WHERE usuario_id = ?", (uid,)).fetchall()]
        for c in contas:
            c["saldo_inicial"] = _centavos_to_reais(c.get("saldo_inicial"), 0.0)
            c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)

        cartoes = [dict(c) for c in conn.execute("SELECT * FROM cartoes WHERE usuario_id = ?", (uid,)).fetchall()]
        for ca in cartoes:
            ca["limite"] = _centavos_to_reais(ca.get("limite"), 0.0)

        contas_map = {f"conta_{c['id']}": c.get("nome") for c in contas}
        pix_map = {f"pix_{c['id']}": c.get("nome") for c in contas}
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

        ultimos_modelos = []
        try:
            rows_modelos = conn.execute(
                """SELECT l.descricao, l.valor, l.meio_pagamento, l.id_categoria, c.nome AS cat_nome, MAX(l.id) AS max_id
                   FROM lancamentos l
                   LEFT JOIN categorias c ON c.id = l.id_categoria
                   WHERE l.usuario_id = ?
                   GROUP BY l.descricao, l.valor, l.meio_pagamento, l.id_categoria, c.nome
                   ORDER BY max_id DESC
                   LIMIT 6""",
                (uid,),
            ).fetchall()
            for r in rows_modelos:
                meio = str(r["meio_pagamento"] or "")
                if meio.startswith("conta_"):
                    meio_label = contas_map.get(meio, "Conta")
                elif meio.startswith("cartao_"):
                    meio_label = cartoes_map.get(meio, "Cartão")
                elif meio.startswith("pix_"):
                    meio_label = f"Pix — {pix_map.get(meio, 'Conta')}"
                else:
                    meio_label = "Dinheiro"
                ultimos_modelos.append({
                    "descricao": r["descricao"],
                    "valor": abs(_centavos_to_reais(r["valor"], 0.0)),
                    "meio_pagamento": meio,
                    "id_categoria": r["id_categoria"],
                    "cat_nome": r["cat_nome"],
                    "meio_label": meio_label,
                })
        except Exception as _e:
            _log.warning("[lancamentos] ultimos modelos uid=%s: %s", uid, _e)

        audit_recente = []
        try:
            audit_recente = [dict(r) for r in conn.execute(
                "SELECT acao, detalhes, criado_em FROM audit_log WHERE usuario_id = ? ORDER BY id DESC LIMIT 6",
                (uid,),
            ).fetchall()]
        except Exception as _e:
            _log.warning("[lancamentos] audit recente uid=%s: %s", uid, _e)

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
            elif mp.startswith("pix_"):
                d["meio_tipo"] = "Pix"
                d["meio_nome"] = pix_map.get(mp, "Pix")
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

        pagination_args = dict(request.args)
        pagination_args.pop("page", None)
        pagination_args["per_page"] = str(per_page)
        pagination_base_qs = urlencode([(k, v) for k, v in pagination_args.items() if str(v or "").strip() != ""])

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
            natureza_filtro=natureza_filtro,
            meio_filtro=meio_filtro,
            recorrencia_filtro=recorrencia_filtro,
            debito_auto_filtro=debito_auto_filtro,
            scope_filtro=scope,
            ultimos_modelos=ultimos_modelos,
            audit_recente=audit_recente,
            total_receitas_periodo=total_receitas_periodo,
            total_despesas_periodo=total_despesas_periodo,
            saldo_periodo=saldo_periodo,
            page=page,
            total_pages=total_pages,
            total_rows=total_rows,
            per_page=per_page,
            pagination_base_qs=pagination_base_qs,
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
        _ensure_lancamentos_runtime(conn, "lancamentos:lancar")
        if request.method == "POST":
            result = _criar_lancamento_from_form(conn, uid)
            conn.commit()
            if result.get("ok"):
                ids = [int(i) for i in result.get("created_ids") or []]
                if ids:
                    _store_undo("create_lancamentos", "Inclusão concluída. Você pode desfazer esta criação.", {"ids": ids})
                    registrar_auditoria(conn, uid, "lancamentos_criados", "lancamentos", ids[-1], f"qtd={len(ids)}", request=request)
                    conn.commit()
                flash("Lançamento salvo!", "success")
                return redirect(url_for('lancamentos.lancar', highlight=str(result.get('last_id') or '')))
            if result.get("duplicate_id"):
                flash("O sistema encontrou um lançamento idêntico e abriu a listagem para conferência.", "warning")
                return redirect(url_for('lancamentos.lancamentos', scope='ALL', highlight=str(result['duplicate_id'])))
            return redirect(url_for('lancamentos.lancar'))

        categorias = _fetch_categorias_visiveis(conn, uid)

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

        contas_map = {f"conta_{c['id']}": c.get("nome") for c in contas}
        pix_map = {f"pix_{c['id']}": c.get("nome") for c in contas}
        cartoes_map = {f"cartao_{c['id']}": c.get("nome") for c in cartoes}
        ultimos_modelos = []
        try:
            rows_modelos = conn.execute(
                """SELECT l.descricao, l.valor, l.meio_pagamento, l.id_categoria, c.nome AS cat_nome, MAX(l.id) AS max_id
                   FROM lancamentos l
                   LEFT JOIN categorias c ON c.id = l.id_categoria
                   WHERE l.usuario_id = ?
                   GROUP BY l.descricao, l.valor, l.meio_pagamento, l.id_categoria, c.nome
                   ORDER BY max_id DESC
                   LIMIT 6""",
                (uid,),
            ).fetchall()
            for r in rows_modelos:
                meio = str(r["meio_pagamento"] or "")
                if meio.startswith("conta_"):
                    meio_label = contas_map.get(meio, "Conta")
                elif meio.startswith("cartao_"):
                    meio_label = cartoes_map.get(meio, "Cartão")
                elif meio.startswith("pix_"):
                    meio_label = f"Pix — {pix_map.get(meio, 'Conta')}"
                else:
                    meio_label = "Dinheiro"
                ultimos_modelos.append({
                    "descricao": r["descricao"],
                    "valor": abs(_centavos_to_reais(r["valor"], 0.0)),
                    "meio_pagamento": meio,
                    "id_categoria": r["id_categoria"],
                    "cat_nome": r["cat_nome"],
                    "meio_label": meio_label,
                })
        except Exception as _e:
            _log.warning("[lancamentos] ultimos modelos lancar uid=%s: %s", uid, _e)

        audit_recente = []
        try:
            audit_recente = [dict(r) for r in conn.execute(
                "SELECT acao, detalhes, criado_em FROM audit_log WHERE usuario_id = ? ORDER BY id DESC LIMIT 6",
                (uid,),
            ).fetchall()]
        except Exception as _e:
            _log.warning("[lancamentos] audit recente lancar uid=%s: %s", uid, _e)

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
            natureza_filtro="",
            meio_filtro="",
            recorrencia_filtro="",
            debito_auto_filtro="",
            scope_filtro="",
            ultimos_modelos=ultimos_modelos,
            audit_recente=audit_recente,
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
        _ensure_lancamentos_runtime(conn, "lancamentos:editar_lancamento")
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
            # Fix vencimento na edição: para cartão deriva do ciclo real; para conta/dinheiro aceita o form
            # PATCH-v4: Inicializar ano_mes_fatura ANTES do uso (UnboundLocalError L.909)
            ano_mes_fatura = None
            _cartao_edit_id = _cartao_id_from_meio(meio_novo)
            if _cartao_edit_id:
                _c_pre = conn.execute("SELECT dia_fechamento, dia_vencimento FROM cartoes WHERE id = ? AND usuario_id = ?", (_cartao_edit_id, uid)).fetchone()
                if _c_pre:
                    _dcomp_pre = _safe_ymd(data_comp_nova)
                    if _dcomp_pre:
                        ano_mes_fatura = _calcular_ano_mes_fatura(_dcomp_pre, int(_c_pre["dia_fechamento"] or 1), int(_c_pre["dia_vencimento"] or 10))
            if _cartao_edit_id and ano_mes_fatura:
                try:
                    from common import _card_cycle_info
                    _c_edit = conn.execute("SELECT dia_fechamento, dia_vencimento FROM cartoes WHERE id = ? AND usuario_id = ?", (_cartao_edit_id, uid)).fetchone()
                    if _c_edit:
                        _cyc = _card_cycle_info(ano_mes_fatura, int(_c_edit["dia_fechamento"] or 1), int(_c_edit["dia_vencimento"] or 10))
                        venc_novo = _cyc["data_vencimento"]
                    else:
                        venc_novo = _safe_ymd(request.form.get("vencimento")) if request.form.get("vencimento") else None
                except Exception as _ev:
                    _log.warning("[lancamentos] vencimento edição cartão fallback: %s", _ev)
                    venc_novo = _safe_ymd(request.form.get("vencimento")) if request.form.get("vencimento") else None
            else:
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
            _store_undo("edit_lancamento", "Alteração salva. Você pode desfazer esta edição.", {"before": _serialize_lancamento(lanc)})
            registrar_auditoria(conn, uid, "lancamento_editado", "lancamentos", int(id), descricao_nova[:120], request=request)
            conn.commit()
            flash("Lançamento atualizado.", "success")
            return redirect(url_for("lancamentos.lancamentos", highlight=str(id), **_list_redirect_args()))

        categorias = _fetch_categorias_visiveis(conn, uid)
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


@bp.route("/api/lancamento/<int:id>/editar", methods=["POST"])
@login_required
def api_editar_lancamento_rapido(id: int):
    """Edição rápida via PWA Lançar Agora."""
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    desc = str(data.get("descricao") or "").strip()[:255]
    valor_reais = data.get("valor_reais")
    if not desc and valor_reais is None:
        return jsonify({"ok": False, "erro": "Nada para atualizar."}), 400
    try:
        valor_cents = int(round(float(valor_reais) * 100)) if valor_reais is not None else None
    except (TypeError, ValueError):
        return jsonify({"ok": False, "erro": "Valor inválido."}), 400
    with get_db_connection() as conn:
        lanc = conn.execute("SELECT id, valor FROM lancamentos WHERE id=? AND usuario_id=?", (id, uid)).fetchone()
        if not lanc:
            return jsonify({"ok": False, "erro": "Não encontrado."}), 404
        updates, params = [], []
        if desc:
            updates.append("descricao=?"); params.append(desc)
        if valor_cents is not None:
            sinal = -1 if int(lanc["valor"] or 0) < 0 else 1
            updates.append("valor=?"); params.append(sinal * abs(valor_cents))
        params.extend([id, uid])
        conn.execute(f"UPDATE lancamentos SET {', '.join(updates)} WHERE id=? AND usuario_id=?", params)
        conn.commit()
    return jsonify({"ok": True})

@bp.route("/deletar_lancamento/<int:id>", methods=["POST"])
@login_required
def deletar_lancamento(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _ensure_lancamentos_runtime(conn, "lancamentos:deletar_lancamento")
        lanc = conn.execute("SELECT * FROM lancamentos WHERE id = ? AND usuario_id = ?", (id, uid)).fetchone()
        if not lanc:
            flash("Lançamento não encontrado.", "warning")
            return redirect(url_for("lancamentos.lancamentos", **_list_redirect_args()))

        _store_undo("delete_lancamento", "Registro removido. Você pode desfazer a exclusão.", {"items": [_serialize_lancamento(lanc)]})
        _estornar_efeito_exclusao(conn, uid, lanc)
        conn.execute("DELETE FROM lancamentos WHERE id = ? AND usuario_id = ?", (id, uid))
        registrar_auditoria(conn, uid, "lancamento_excluido", "lancamentos", int(id), str(lanc["descricao"] or "")[:120], request=request)
        conn.commit()
        flash("Lançamento excluído com sucesso.", "success")

    return redirect(url_for("lancamentos.lancamentos", **_list_redirect_args()))


@bp.route("/dismiss_undo", methods=["POST"])
@login_required
def dismiss_undo():
    """Remove o banner de undo da sessão sem desfazer a ação (chamado por AJAX)."""
    session.pop("undo_last_action", None)
    return ("", 204)


@bp.route("/desfazer_ultima_acao", methods=["POST"])
@login_required
def desfazer_ultima_acao():
    uid = int(current_user.id)
    undo = session.pop("undo_last_action", None)
    if not undo:
        flash("Nenhuma ação recente disponível para desfazer.", "info")
        return redirect(request.form.get("next") or url_for("lancamentos.lancamentos"))

    payload = undo.get("payload") or {}
    action = undo.get("action") or ""
    restored_id = None
    with get_db_connection() as conn:
        _ensure_lancamentos_runtime(conn, "lancamentos:desfazer_ultima_acao")
        if action == "create_lancamentos":
            ids = [int(i) for i in payload.get("ids") or []]
            for lid in ids:
                row = conn.execute("SELECT * FROM lancamentos WHERE id = ? AND usuario_id = ?", (lid, uid)).fetchone()
                if row:
                    _estornar_efeito_exclusao(conn, uid, row)
                    conn.execute("DELETE FROM lancamentos WHERE id = ? AND usuario_id = ?", (lid, uid))
            registrar_auditoria(conn, uid, "undo_create_lancamentos", "lancamentos", ids[-1] if ids else None, f"qtd={len(ids)}", request=request)
            flash("Inclusão desfeita com sucesso.", "success")
        elif action == "delete_lancamento":
            items = payload.get("items") or []
            for item in items:
                restored_id = _restaurar_lancamento(conn, uid, item) or restored_id
            registrar_auditoria(conn, uid, "undo_delete_lancamento", "lancamentos", restored_id, f"qtd={len(items)}", request=request)
            flash("Exclusão desfeita com sucesso.", "success")
        elif action == "edit_lancamento":
            before = payload.get("before") or {}
            lid = int(before.get("id") or 0)
            current = conn.execute("SELECT * FROM lancamentos WHERE id = ? AND usuario_id = ?", (lid, uid)).fetchone()
            if current:
                _ajustar_saldo_por_edicao_lancamento(conn, uid, current, before.get("meio_pagamento"), int(before.get("valor") or 0), before.get("realizado") or "SIM")
                conn.execute(
                    """
                    UPDATE lancamentos
                       SET valor = ?, descricao = ?, cliente_fornecedor = ?, id_categoria = ?, id_subcategoria = ?,
                           meio_pagamento = ?, ano_mes_fatura = ?, ano_mes_ciclo = ?, data_competencia = ?,
                           vencimento = ?, data_pagamento = ?, realizado = ?, compartilhada = ?, casa_id = ?,
                           notas = ?, tags = ?
                     WHERE id = ? AND usuario_id = ?
                    """,
                    (
                        int(before.get("valor") or 0), before.get("descricao"), before.get("cliente_fornecedor"),
                        before.get("id_categoria"), before.get("id_subcategoria"), before.get("meio_pagamento"),
                        before.get("ano_mes_fatura"), before.get("ano_mes_ciclo"), before.get("data_competencia"),
                        before.get("vencimento"), before.get("data_pagamento"), before.get("realizado"),
                        int(before.get("compartilhada") or 0), before.get("casa_id"), before.get("notas"), before.get("tags"),
                        lid, uid,
                    ),
                )
                restored_id = lid
            registrar_auditoria(conn, uid, "undo_edit_lancamento", "lancamentos", restored_id, None, request=request)
            flash("Alteração desfeita com sucesso.", "success")
        elif action == "pay_lancamentos":
            items = payload.get("items") or []
            for item in items:
                lid = int(item.get("id") or 0)
                row = conn.execute("SELECT * FROM lancamentos WHERE id = ? AND usuario_id = ?", (lid, uid)).fetchone()
                if not row:
                    continue
                meio = str(row["meio_pagamento"] or "")
                if meio.startswith("conta_") and str(item.get("realizado") or "NAO").upper() == "NAO" and str(row["realizado"] or "SIM").upper() == "SIM":
                    try:
                        conta_id = int(meio.split("_")[1])
                        _ajustar_saldo_conta(conn, conta_id, -int(row["valor"] or 0), uid)
                    except Exception as _e:
                        _log.error("[lancamentos] undo pagamento conta=%s: %s", meio, _e)
                conn.execute(
                    "UPDATE lancamentos SET realizado = ?, data_pagamento = ? WHERE id = ? AND usuario_id = ?",
                    (item.get("realizado") or "NAO", item.get("data_pagamento"), lid, uid),
                )
                restored_id = lid
            registrar_auditoria(conn, uid, "undo_pay_lancamentos", "lancamentos", restored_id, f"qtd={len(items)}", request=request)
            flash("Liquidação desfeita com sucesso.", "success")
        elif action == "bulk_categoria":
            items = payload.get("items") or []
            for item in items:
                conn.execute(
                    "UPDATE lancamentos SET id_categoria = ?, id_subcategoria = ? WHERE id = ? AND usuario_id = ?",
                    (item.get("id_categoria"), item.get("id_subcategoria"), int(item.get("id") or 0), uid),
                )
                restored_id = int(item.get("id") or 0)
            registrar_auditoria(conn, uid, "undo_bulk_categoria", "lancamentos", restored_id, f"qtd={len(items)}", request=request)
            flash("Reclassificação em lote desfeita com sucesso.", "success")
        elif action == "bulk_delete":
            items = payload.get("items") or []
            for item in items:
                restored_id = _restaurar_lancamento(conn, uid, item) or restored_id
            registrar_auditoria(conn, uid, "undo_bulk_delete", "lancamentos", restored_id, f"qtd={len(items)}", request=request)
            flash("Exclusão em lote desfeita com sucesso.", "success")
        else:
            flash("Esta ação ainda não pode ser desfeita.", "info")
        conn.commit()

    destino = request.form.get("next") or url_for("lancamentos.lancamentos")
    if restored_id and "highlight=" not in destino:
        sep = "&" if "?" in destino else "?"
        destino = f"{destino}{sep}highlight={restored_id}"
    return redirect(destino)


@bp.route("/atualizar_categoria_lote", methods=["POST"])
@login_required
def atualizar_categoria_lote():
    uid = int(current_user.id)
    ids_raw = request.form.getlist("ids")
    if not ids_raw:
        flash("Selecione pelo menos um lançamento.", "warning")
        return redirect(url_for("lancamentos.lancamentos", **_list_redirect_args()))
    ids = [int(i) for i in ids_raw if str(i).isdigit()]
    with get_db_connection() as conn:
        _ensure_lancamentos_runtime(conn, "lancamentos:atualizar_categoria_lote")
        id_categoria, id_sub = _validar_categoria_subcategoria(conn, uid, request.form.get("id_categoria") or None, request.form.get("id_subcategoria") or None)
        rows = conn.execute(
            f"SELECT id, id_categoria, id_subcategoria FROM lancamentos WHERE usuario_id = ? AND id IN ({','.join(['?']*len(ids))})",
            [uid, *ids],
        ).fetchall()
        prev = [dict(r) for r in rows]
        conn.execute(
            f"UPDATE lancamentos SET id_categoria = ?, id_subcategoria = ? WHERE usuario_id = ? AND id IN ({','.join(['?']*len(ids))})",
            [int(id_categoria) if id_categoria else None, id_sub, uid, *ids],
        )
        _store_undo("bulk_categoria", "Reclassificação em lote concluída. Você pode desfazer.", {"items": prev})
        registrar_auditoria(conn, uid, "bulk_categoria", "lancamentos", ids[-1] if ids else None, f"qtd={len(ids)}", request=request)
        conn.commit()
        flash(f"{len(ids)} lançamento(s) reclassificado(s).", "success")
    return redirect(url_for("lancamentos.lancamentos", **_list_redirect_args()))


@bp.route("/deletar_lote", methods=["POST"])
@login_required
def deletar_lote():
    uid = int(current_user.id)
    ids_raw = request.form.getlist("ids")
    if not ids_raw:
        flash("Selecione pelo menos um lançamento.", "warning")
        return redirect(url_for("lancamentos.lancamentos", **_list_redirect_args()))
    ids = [int(i) for i in ids_raw if str(i).isdigit()]
    with get_db_connection() as conn:
        _ensure_lancamentos_runtime(conn, "lancamentos:deletar_lote")
        rows = conn.execute(
            f"SELECT * FROM lancamentos WHERE usuario_id = ? AND id IN ({','.join(['?']*len(ids))})",
            [uid, *ids],
        ).fetchall()
        payload_items = [_serialize_lancamento(r) for r in rows]
        for row in rows:
            _estornar_efeito_exclusao(conn, uid, row)
            conn.execute("DELETE FROM lancamentos WHERE id = ? AND usuario_id = ?", (int(row["id"]), uid))
        _store_undo("bulk_delete", "Exclusão em lote concluída. Você pode desfazer.", {"items": payload_items})
        registrar_auditoria(conn, uid, "bulk_delete", "lancamentos", ids[-1] if ids else None, f"qtd={len(rows)}", request=request)
        conn.commit()
        flash(f"{len(rows)} lançamento(s) excluído(s).", "success")
    return redirect(url_for("lancamentos.lancamentos", **_list_redirect_args()))


# =============================================================================
# DUPLICAR LANÇAMENTO
# =============================================================================

@bp.route("/duplicar_lancamento/<int:id>", methods=["POST"])
@login_required
def duplicar_lancamento(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _ensure_lancamentos_runtime(conn, "lancamentos:duplicar_lancamento")
        lanc = conn.execute("SELECT * FROM lancamentos WHERE id = ? AND usuario_id = ?", (id, uid)).fetchone()
        if not lanc:
            flash("Lançamento não encontrado.", "warning")
            return redirect(url_for("lancamentos.lancamentos", **_list_redirect_args()))

        hoje = date.today().strftime("%Y-%m-%d")
        novo_id = _inserir_lancamento(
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
        _store_undo("create_lancamentos", "Duplicação concluída. Você pode desfazer esta inclusão.", {"ids": [int(novo_id)]})
        registrar_auditoria(conn, uid, "lancamento_duplicado", "lancamentos", int(novo_id), str(lanc["descricao"] or "")[:120], request=request)
        conn.commit()
        flash("Lançamento duplicado com sucesso.", "success")

    return redirect(url_for("lancamentos.lancamentos", highlight=str(novo_id), **_list_redirect_args()))


# =============================================================================
# MARCAR COMO PAGO RÁPIDO
# =============================================================================

@bp.route("/pagar_lancamento/<int:id>", methods=["POST"])
@login_required
def pagar_lancamento(id: int):
    """Marca lançamento como pago/recebido com a data de hoje."""
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _ensure_lancamentos_runtime(conn, "lancamentos:pagar_lancamento")
        lanc = conn.execute("SELECT * FROM lancamentos WHERE id = ? AND usuario_id = ?", (id, uid)).fetchone()
        if not lanc:
            flash("Lançamento não encontrado.", "warning")
            return redirect(url_for("lancamentos.lancamentos", **_list_redirect_args()))

        hoje = date.today().strftime("%Y-%m-%d")
        meio = str(lanc["meio_pagamento"] or "")
        if meio.startswith("conta_") and str(lanc["realizado"] or "SIM").upper() == "NAO":
            try:
                conta_id = int(meio.split("_")[1])
                _ajustar_saldo_conta(conn, conta_id, int(lanc["valor"] or 0), uid)
            except Exception as _e:
                _log.error("[lancamentos] Falha ao ajustar saldo ao pagar lancamento id=%s conta=%s: %s", id, meio, _e)

        _store_undo("pay_lancamentos", "Liquidação concluída. Você pode desfazer.", {"items": [{"id": int(id), "realizado": lanc["realizado"], "data_pagamento": lanc["data_pagamento"]}]})
        conn.execute(
            "UPDATE lancamentos SET realizado = 'SIM', data_pagamento = ? WHERE id = ? AND usuario_id = ?",
            (hoje, id, uid)
        )
        registrar_auditoria(conn, uid, "lancamento_pago", "lancamentos", int(id), str(lanc["descricao"] or "")[:120], request=request)
        conn.commit()
        flash("Lançamento marcado como pago.", "success")

    return redirect(url_for("lancamentos.lancamentos", highlight=str(id), **_list_redirect_args()))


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
        _ensure_lancamentos_runtime(conn, "lancamentos:pagar_pendentes_lote")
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

# =============================================================================
# IA — CATEGORIZAR EM LOTE (Etapa 4)
# =============================================================================

@bp.route("/api/ia/categorizar-lote", methods=["POST"])
@login_required
def api_ia_categorizar_lote():
    """Sugere categorias para lançamentos sem categoria via IA.
    Body JSON: {"ids": [1,2,3]}  — se omitido, busca os 50 primeiros sem categoria do mês atual.
    Modo avulso: {"descricao_avulsa": "Mercado", "valor": 50.0} — sugestão para texto livre (Lançar Rápido).
    Retorna sugestões para revisão. Não salva nada.
    """
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}

    # ── Modo avulso: sugestão para uma descrição sem ID de lançamento ─────────
    descricao_avulsa = (data.get("descricao_avulsa") or "").strip()
    if descricao_avulsa:
        valor_avulso = float(data.get("valor") or 0)
        valor_cents  = int(round(abs(valor_avulso) * 100))
        tipo_lancamento = str(data.get("tipo_lancamento") or data.get("tipo") or "").strip().lower()
        tipo_preferido = 'Receita' if tipo_lancamento in {'receita', 'entrada'} else 'Despesa'
        valor_assinado = valor_cents if tipo_preferido == 'Receita' else -valor_cents
        with get_db_connection() as conn:
            from database import _ensure_user_config
            cfg = _ensure_user_config(conn, uid)
            from ai_services import categorizar_lote
            # Usa id=-1 como placeholder — não será salvo
            lancamentos_avulso = [{"id": -1, "descricao": descricao_avulsa, "valor": valor_assinado}]
            resultado = categorizar_lote(conn, uid, lancamentos_avulso, cfg, tipo_preferido=tipo_preferido)
        # Normaliza resposta para o frontend do Lançar Rápido
        sug = next((s for s in (resultado.get("sugestoes") or []) if s.get("id") == -1), None)
        if sug and sug.get("id_categoria"):
            return jsonify({"ok": True, "sugestoes": [sug]})
        return jsonify({"ok": False, "sugestoes": []})

    ids_raw = data.get("ids") or []

    with get_db_connection() as conn:
        _ensure_lancamentos_runtime(conn, "lancamentos:api_ia_categorizar_lote")
        from common import _lancamentos_sql_ctx, _visao_where as _vw
        _, lanc_expr = _lancamentos_sql_ctx(conn, "lancamentos:api_ia_categorizar_lote")
        where_vis, params_vis, _, _ = _vw(conn, uid)

        if ids_raw:
            # Valida que os IDs pertencem ao usuário e não têm categoria
            placeholders = ",".join("?" * min(len(ids_raw), 50))
            ids_int = [int(i) for i in ids_raw[:50] if str(i).isdigit()]
            if not ids_int:
                return jsonify({"ok": False, "mensagem": "Nenhum ID válido fornecido."}), 400
            rows = conn.execute(
                f"SELECT id, descricao, valor FROM lancamentos "
                f"WHERE {where_vis} AND id IN ({placeholders}) AND id_categoria IS NULL",
                (*params_vis, *ids_int),
            ).fetchall()
        else:
            # Busca automaticamente os primeiros 50 sem categoria
            rows = conn.execute(
                f"SELECT id, descricao, valor FROM lancamentos "
                f"WHERE {where_vis} AND id_categoria IS NULL "
                f"ORDER BY data_competencia DESC LIMIT 50",
                (*params_vis,),
            ).fetchall()

        if not rows:
            return jsonify({"ok": False, "mensagem": "Nenhum lançamento sem categoria encontrado."}), 200

        from database import _ensure_user_config
        cfg = _ensure_user_config(conn, uid)
        from ai_services import categorizar_lote
        lancamentos = [{"id": r["id"], "descricao": r["descricao"], "valor": r["valor"]} for r in rows]
        resultado = categorizar_lote(conn, uid, lancamentos, cfg)

    return jsonify(resultado)


@bp.route("/api/ia/categorizar-lote/salvar", methods=["POST"])
@login_required
def api_ia_categorizar_lote_salvar():
    """Aplica as categorias selecionadas pelo usuário. Nunca sobrescreve categoria existente.
    Body JSON: {"itens": [{"id":1,"id_categoria":5,"id_subcategoria":null}, ...]}
    """
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    itens = data.get("itens") or []
    if not itens:
        return jsonify({"ok": False, "mensagem": "Nenhum item para salvar."}), 400

    salvos = 0
    with get_db_connection() as conn:
        for item in itens[:50]:
            try:
                lid = int(item.get("id") or 0)
                cid = int(item.get("id_categoria") or 0)
                sid = item.get("id_subcategoria")
                sid = int(sid) if sid else None
                if not lid or not cid:
                    continue
                # Segurança: verifica ownership e que ainda está sem categoria
                lanc = conn.execute(
                    "SELECT id FROM lancamentos WHERE id=? AND usuario_id=? AND id_categoria IS NULL",
                    (lid, uid),
                ).fetchone()
                if not lanc:
                    continue  # não pertence ao usuário ou já tem categoria
                # Valida categoria
                cat = conn.execute(
                    "SELECT id FROM categorias WHERE id=? AND (usuario_id=? OR usuario_id IS NULL) AND ativo=1",
                    (cid, uid),
                ).fetchone()
                if not cat:
                    continue
                conn.execute(
                    "UPDATE lancamentos SET id_categoria=?, id_subcategoria=? WHERE id=? AND usuario_id=?",
                    (cid, sid, lid, uid),
                )
                salvos += 1
            except (ValueError, TypeError) as _e:
                _log.warning("[lancamentos] categorizar_lote_salvar item=%s: %s", item, _e)
                continue
        conn.commit()

    return jsonify({"ok": True, "salvos": salvos})


# =============================================================================
# MINI-APP LANÇAR RÁPIDO (Etapa 5)
# =============================================================================

@bp.route("/lancar-rapido", methods=["GET", "POST"])
@login_required
def lancar_rapido():
    """Serve o mini-app PWA de lançamento rápido."""
    uid = int(current_user.id)
    if request.method == "POST":
        parts = [
            (request.form.get("title") or "").strip(),
            (request.form.get("text") or "").strip(),
            (request.form.get("url") or "").strip(),
        ]
        shared_text = "\n".join([p for p in parts if p]).strip()
    else:
        shared_text = (request.args.get("texto") or "").strip()
    with get_db_connection() as conn:
        categorias = _fetch_categorias_visiveis(conn, uid)
        contas = [dict(r) for r in conn.execute(
            "SELECT id, nome FROM contas WHERE usuario_id=? ORDER BY nome", (uid,)
        ).fetchall()]
        cartoes = [dict(r) for r in conn.execute(
            "SELECT id, nome FROM cartoes WHERE usuario_id=? ORDER BY nome", (uid,)
        ).fetchall()]
        # Busca subcategorias agrupadas por categoria
        subs_raw = conn.execute(
            "SELECT id, nome, id_categoria FROM subcategorias "
            "WHERE (usuario_id=? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 "
            "ORDER BY id_categoria, nome",
            (uid,)
        ).fetchall()
        subcategorias_map = {}
        for s in subs_raw:
            cid = s["id_categoria"]
            if cid not in subcategorias_map:
                subcategorias_map[cid] = []
            subcategorias_map[cid].append({"id": s["id"], "nome": s["nome"]})
    return render_template(
        "lancar_rapido.html",
        categorias=categorias,
        contas=contas,
        cartoes=cartoes,
        subcategorias_map=subcategorias_map,
        app_version=APP_VERSION,
        shared_text=shared_text,
    )


@bp.route("/assistente-pwa", methods=["GET"])
@login_required
def assistente_pwa():
    params = {"aba": "assistente"}
    modo = (request.args.get("modo") or "").strip().lower()
    if modo in {"lancar", "perguntar"}:
        params["modo"] = modo
    texto = (request.args.get("texto") or "").strip()
    if texto:
        params["texto"] = texto
    acao = (request.args.get("acao") or "").strip().lower()
    if acao == "foto":
        params["acao"] = "foto"
    source = (request.args.get("source") or "").strip()
    if source:
        params["source"] = source
    legacy = (request.args.get("legacy") or "").strip()
    if legacy:
        params["legacy"] = legacy
    return redirect(url_for('.lancar_rapido', **params))


@bp.route("/api/quick/snapshot", methods=["GET"])
@login_required
def api_quick_snapshot():
    """Snapshot leve: saldo do dia + saldo do mês + últimos lançamentos de hoje."""
    uid = int(current_user.id)
    hoje = date.today()
    mes = hoje.strftime("%Y-%m")
    hoje_str = hoje.isoformat()

    with get_db_connection() as conn:
        from financial_queries import resumo_fluxo_mes
        from common import _visao_where as _vw, _lancamentos_sql_ctx

        _, lanc_expr = _lancamentos_sql_ctx(conn, "quick:snapshot")
        where_vis, params_vis, _, _ = _vw(conn, uid)
        where_vis_l, params_vis_l, _, _ = _vw(conn, uid, alias="l")

        fluxo = resumo_fluxo_mes(conn, uid, mes, contexto="quick:snapshot:fluxo")
        entradas_mes = _centavos_to_reais(fluxo["entradas_cent"], 0.0)
        saidas_mes   = _centavos_to_reais(fluxo["saidas_cent"], 0.0)
        saldo_mes    = round(entradas_mes - saidas_mes, 2)

        # Saldo do dia
        rows_dia = conn.execute(
            f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos "
            f"WHERE {where_vis} AND {lanc_expr['date_ref']} = ?",
            (*params_vis, hoje_str),
        ).fetchone()
        saldo_dia = _centavos_to_reais(rows_dia["total"], 0.0)

        # Últimos lançamentos de hoje (alias l. evita ambiguidade no JOIN)
        rows_hoje = conn.execute(
            f"SELECT l.id, l.descricao, l.valor, c.nome AS cat_nome "
            f"FROM lancamentos l "
            f"LEFT JOIN categorias c ON c.id = l.id_categoria "
            f"WHERE {where_vis_l} AND {lanc_expr['date_ref']} = ? "
            f"ORDER BY l.id DESC LIMIT 20",
            (*params_vis_l, hoje_str),
        ).fetchall()
        lancamentos_hoje = [
            {"id": r["id"], "descricao": r["descricao"],
             "valor": _centavos_to_reais(r["valor"], 0.0),
             "cat_nome": r["cat_nome"] or "Sem categoria"}
            for r in rows_hoje
        ]

        # Top 5 categorias do mês (para aba Mês)
        from financial_queries import top_categorias_despesa
        top_cats = top_categorias_despesa(conn, uid, contexto="quick:snapshot:top", mes_ref=mes, limit=5)
        total_top_cats_cent = sum(int((c or {}).get("total_cent") or 0) for c in (top_cats or []))

        # Orçamento total x realizado (barra de progresso)
        orc_total = conn.execute(
            "SELECT COALESCE(SUM(o.valor),0) AS total FROM orcamentos o "
            "JOIN categorias c ON c.id = o.id_categoria "
            "WHERE o.usuario_id=? AND o.ano_mes=? AND c.tipo='Despesa'",
            (uid, mes),
        ).fetchone()["total"]
        orc_pct = round(fluxo["saidas_cent"] / orc_total * 100, 1) if orc_total > 0 else 0.0

        # Últimos 7 lançamentos do mês (para aba Mês)
        rows_mes = conn.execute(
            f"SELECT l.id, l.descricao, l.valor, c.nome AS cat_nome "
            f"FROM lancamentos l "
            f"LEFT JOIN categorias c ON c.id = l.id_categoria "
            f"WHERE {where_vis_l} AND strftime('%Y-%m', {lanc_expr['date_ref']}) = ? "
            f"ORDER BY l.id DESC LIMIT 7",
            (*params_vis_l, mes),
        ).fetchall()
        lancamentos_mes = [
            {"id": r["id"], "descricao": r["descricao"],
             "valor": _centavos_to_reais(r["valor"], 0.0),
             "cat_nome": r["cat_nome"] or "Sem categoria"}
            for r in rows_mes
        ]

    return jsonify({
        "ok": True,
        "saldo_mes": saldo_mes,
        "entradas_mes": entradas_mes,
        "saidas_mes": saidas_mes,
        "saldo_dia": saldo_dia,
        "orc_pct": orc_pct,
        "lancamentos_hoje": lancamentos_hoje,
        "lancamentos_mes": lancamentos_mes,
        "top_cats": [
            {
                "nome": c.get("categoria") or c.get("nome") or c.get("cat") or "Sem categoria",
                "valor": _centavos_to_reais(c.get("total_cent", 0), 0.0),
                "pct": round(
                    float(c.get("pct", 0) or 0)
                    if c.get("pct") is not None
                    else ((int(c.get("total_cent", 0) or 0) / total_top_cats_cent * 100) if total_top_cats_cent > 0 else 0.0),
                    1,
                ),
            }
            for c in (top_cats or [])
        ],
        "mes": mes,
        "hoje": hoje_str,
    })


@bp.route("/api/quick/lancar", methods=["POST"])
@login_required
def api_quick_lancar():
    """Salva um lançamento rápido. Body JSON."""
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}

    descricao  = str(data.get("descricao") or "").strip()[:255]
    valor_raw  = data.get("valor")  # float em reais, negativo = despesa
    data_lanc  = str(data.get("data") or date.today().isoformat()).strip()[:10]
    id_cat     = data.get("id_categoria")
    id_sub     = data.get("id_subcategoria")
    meio       = str(data.get("meio_pagamento") or "dinheiro").strip()[:40]
    realizado  = "SIM" if data.get("realizado", True) else "NAO"
    notas      = str(data.get("notas") or "")[:500] or None
    tipo       = str(data.get("tipo") or "gasto").strip().lower()
    try:
        parcelas = max(1, min(int(data.get("parcelas") or 1), 360))
    except (TypeError, ValueError):
        parcelas = 1

    if not descricao:
        return jsonify({"ok": False, "mensagem": "Descrição obrigatória."}), 400
    try:
        valor_reais = float(valor_raw or 0)
    except (TypeError, ValueError):
        return jsonify({"ok": False, "mensagem": "Valor inválido."}), 400
    if valor_reais == 0:
        return jsonify({"ok": False, "mensagem": "Valor não pode ser zero."}), 400

    # Valida data
    try:
        datetime.strptime(data_lanc, "%Y-%m-%d")
    except ValueError:
        data_lanc = date.today().isoformat()

    valor_cents = int(round(valor_reais * 100))

    with get_db_connection() as conn:
        _ensure_lancamentos_runtime(conn, "quick:lancar")

        # Valida categoria (se informada)
        if id_cat:
            try:
                id_cat = int(id_cat)
                cat_ok = conn.execute(
                    "SELECT id FROM categorias WHERE id=? AND (usuario_id=? OR usuario_id IS NULL) AND ativo=1",
                    (id_cat, uid),
                ).fetchone()
                if not cat_ok:
                    id_cat = None
            except (TypeError, ValueError):
                id_cat = None

        id_sub_int = None
        if id_sub and id_cat:
            try:
                id_sub_int = int(id_sub)
                sub_ok = conn.execute(
                    "SELECT id FROM subcategorias WHERE id=? AND id_categoria=? AND (usuario_id=? OR usuario_id IS NULL)",
                    (id_sub_int, id_cat, uid),
                ).fetchone()
                if not sub_ok:
                    id_sub_int = None
            except (TypeError, ValueError):
                id_sub_int = None

        # Normaliza sinal pelo tipo de categoria
        valor_cents = _normalizar_valor_por_categoria(conn, id_cat, valor_cents)
        created_ids = []
        lanc_id = None

        if tipo == "parcelado" and parcelas > 1:
            import uuid as _uuid
            grupo = f"PARC-{_uuid.uuid4().hex[:10].upper()}"
            total_abs = abs(valor_cents)
            sinal = -1 if valor_cents < 0 else 1
            base = total_abs // parcelas
            resto = total_abs % parcelas
            for i in range(1, parcelas + 1):
                dt = _add_months(data_lanc, i - 1)
                desc_p = f"{descricao} ({i}/{parcelas})"
                val_p = sinal * int(base + resto if i == parcelas else base)
                lid = _inserir_lancamento(conn, uid, val_p, desc_p, None, id_cat, id_sub_int, meio, dt, None, None, "NAO", 0, grupo_parcelas=grupo, parcela_atual=i, parcelas_total=parcelas, notas=notas)
                created_ids.append(int(lid))
            lanc_id = created_ids[0]
        elif tipo == "assinatura":
            lanc_id = _inserir_lancamento(conn, uid, valor_cents, descricao, None, id_cat, id_sub_int, meio, data_lanc, None, data_lanc if realizado == "SIM" else None, realizado, 0, parcelas_total=1, notas=notas)
            created_ids.append(int(lanc_id))
            try:
                # Usa dia_vencimento enviado pelo frontend (campo "Cobrado todo dia X")
                # Se não informado, deriva da data do lançamento
                dia_venc_req = data.get("dia_vencimento")
                if dia_venc_req and isinstance(dia_venc_req, (int, float)) and 1 <= int(dia_venc_req) <= 31:
                    dia_venc = int(dia_venc_req)
                    _, dia_semana, mes_vencimento = dia_referencia_para_recorrencia(data_lanc, "mensal")
                else:
                    dia_venc, dia_semana, mes_vencimento = dia_referencia_para_recorrencia(data_lanc, "mensal")
                criar_recorrencia(conn, uid, descricao=descricao, valor_centavos=valor_cents, id_categoria=id_cat, id_subcategoria=id_sub_int, meio_pagamento=meio, dia_vencimento=dia_venc, frequencia="mensal", debito_automatico=0, dia_semana=dia_semana, mes_vencimento=mes_vencimento)
                conn.execute("UPDATE lancamentos SET recorrente=1, periodicidade=? WHERE id=? AND usuario_id=?", ("mensal", lanc_id, uid))
            except Exception as _e_rec:
                _log.warning("[lancamentos] quick:assinatura recorrencia uid=%s: %s", uid, _e_rec)
        else:
            lanc_id = _inserir_lancamento(conn, uid, valor_cents, descricao, None, id_cat, id_sub_int, meio, data_lanc, None, data_lanc if realizado == "SIM" else None, realizado, 0, parcelas_total=1, notas=notas)
            created_ids.append(int(lanc_id))
        conn.commit()

    return jsonify({"ok": True, "id": lanc_id, "ids": created_ids, "parcelas": len(created_ids), "valor": round(abs(valor_cents) / 100, 2), "descricao": descricao})
