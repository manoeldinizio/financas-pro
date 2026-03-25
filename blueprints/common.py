from __future__ import annotations

import calendar
import logging
import secrets
import sqlite3
from datetime import date, datetime, timedelta
import uuid
from typing import Any, Dict, List, Optional, Tuple

from flask import session

from database import ensure_defensive_schema_compatibility, registrar_fallback_colunas

from implantacao_snapshots import table_cols
from taxonomy import category_match_key, canonicalize_category_name, canonicalize_subcategory_name, subcategory_match_key

from services import (
    _normalizar_valor_por_categoria,
    _conta_id_from_meio,
    _cartao_id_from_meio,
    _ajustar_saldo_conta,
    _centavos_to_reais,
    _safe_ymd,
    _ym_from_date,
    _month_last_day,
    _ym_add,
    _calcular_ano_mes_fatura,
    _calcular_ano_mes_ciclo,
    _fingerprint,
)

_log = logging.getLogger(__name__)



def _sql_col_common(alias: Optional[str], cols: set[str], col: str, fallback: str) -> str:
    prefix = f"{alias}." if alias else ""
    return f"{prefix}{col}" if col in cols else fallback


def _ensure_runtime_schema_common(conn: sqlite3.Connection, contexto: str, table: str = "lancamentos", required: Optional[List[str]] = None) -> set[str]:
    required = required or []
    cols_before = table_cols(conn, table, contexto=f'{contexto}:pre') if table else set()
    missing = [c for c in required if c not in cols_before]
    if missing:
        registrar_fallback_colunas(contexto, table, missing, level='warning')
    ensure_defensive_schema_compatibility(conn)
    return table_cols(conn, table, contexto=contexto) if table else cols_before


def _lancamentos_sql_ctx(conn: sqlite3.Connection, contexto: str, alias: Optional[str] = None, required: Optional[List[str]] = None) -> Tuple[set[str], Dict[str, str]]:
    base_required = [
        "cliente_fornecedor", "notas", "tags", "realizado", "vencimento",
        "data_pagamento", "ano_mes_fatura", "ano_mes_ciclo", "recorrente",
        "compartilhada", "casa_id", "periodicidade",
    ]
    wanted = list(dict.fromkeys(base_required + list(required or [])))
    cols = _ensure_runtime_schema_common(conn, contexto, table="lancamentos", required=wanted)
    prefix = f"{alias}." if alias else ""
    data_comp = f"{prefix}data_competencia"

    exprs: Dict[str, str] = {
        "data_competencia": data_comp,
        "cliente_fornecedor": _sql_col_common(alias, cols, "cliente_fornecedor", "''"),
        "notas": _sql_col_common(alias, cols, "notas", "''"),
        "tags": _sql_col_common(alias, cols, "tags", "''"),
        "realizado": _sql_col_common(alias, cols, "realizado", "'SIM'"),
        "vencimento": _sql_col_common(alias, cols, "vencimento", "NULL"),
        "data_pagamento": _sql_col_common(alias, cols, "data_pagamento", "NULL"),
        "recorrente": _sql_col_common(alias, cols, "recorrente", "0"),
        "periodicidade": _sql_col_common(alias, cols, "periodicidade", "''"),
        "compartilhada": _sql_col_common(alias, cols, "compartilhada", "0"),
        "casa_id": _sql_col_common(alias, cols, "casa_id", "NULL"),
    }
    exprs["ano_mes_fatura"] = _sql_col_common(alias, cols, "ano_mes_fatura", f"strftime('%Y-%m', {data_comp})")
    exprs["ano_mes_ciclo"] = _sql_col_common(alias, cols, "ano_mes_ciclo", exprs["ano_mes_fatura"])
    exprs["date_ref"] = f"COALESCE({exprs['data_pagamento']}, {data_comp})"
    exprs["ciclo_ref"] = f"COALESCE({exprs['ano_mes_ciclo']}, {exprs['ano_mes_fatura']}, strftime('%Y-%m', {data_comp}))"
    return cols, exprs

# =============================================================================
# MODO CASA (ISOLAMENTO POR CASA_ID)
# =============================================================================

def _get_user_casa_id(conn: sqlite3.Connection, uid: int) -> Optional[str]:
    try:
        row = conn.execute("SELECT casa_id FROM usuarios WHERE id = ?", (uid,)).fetchone()
        if row and row["casa_id"]:
            return str(row["casa_id"])
    except Exception as _e:
        _log.debug("[common] _get_user_casa_id uid=%s: %s", uid, _e)
    return None

def _visao_where(conn: sqlite3.Connection, uid: int, alias: Optional[str] = None) -> Tuple[str, List[Any], bool, Optional[str]]:
    """Retorna (where_sql, params, modo_casa_efetivo, casa_id).

    Observação: usamos a conexão já aberta (conn) para evitar abrir uma nova
    conexão SQLite a cada chamada (performance e simplicidade).

    BUG-009 FIX: session.get() pode falhar fora de contexto de request (ex: scheduler).
    Usamos try/except para degradar graciosamente sem modo_casa nesse caso.
    """
    ensure_defensive_schema_compatibility(conn)
    try:
        from flask import has_request_context
        modo_casa = bool(session.get("modo_casa", False)) if has_request_context() else False
    except Exception as _e:
        _log.debug("[common] _visao_where modo_casa fallback uid=%s: %s", uid, _e)
        modo_casa = False
    casa_id = _get_user_casa_id(conn, uid)
    p = f"{alias}." if alias else ""

    if (not modo_casa) or (not casa_id):
        return f"{p}usuario_id = ?", [uid], False, casa_id

    return f"({p}usuario_id = ? OR ({p}compartilhada = 1 AND {p}casa_id = ?))", [uid, casa_id], True, casa_id

def _gerar_codigo_casa(conn: sqlite3.Connection) -> str:
    for _ in range(30):
        codigo = f"CASA-{secrets.randbelow(900000) + 100000}"
        row = conn.execute("SELECT 1 FROM casas WHERE codigo = ?", (codigo,)).fetchone()
        if not row:
            return codigo
    return f"CASA-{uuid.uuid4().hex[:8].upper()}"


# =============================================================================
# FUNÇÕES AUXILIARES DE ORÇAMENTO E LANÇAMENTO
# =============================================================================

def _fetch_categorias_visiveis(conn: sqlite3.Connection, uid: int) -> List[Dict[str, Any]]:
    rows = [dict(r) for r in conn.execute(
        "SELECT id, nome, tipo, usuario_id FROM categorias WHERE (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 ORDER BY tipo, nome, id",
        (uid,),
    ).fetchall()]
    escolhidas: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for row in rows:
        tipo_key, nome_key = category_match_key(row.get("tipo"), row.get("nome"))
        key = (tipo_key, nome_key)
        atual = escolhidas.get(key)
        row["nome"] = canonicalize_category_name(row.get("tipo"), row.get("nome")) or (row.get("nome") or "")
        if atual is None:
            escolhidas[key] = row
            continue
        atual_user = int(atual.get("usuario_id") or 0) == uid
        row_user = int(row.get("usuario_id") or 0) == uid
        if row_user and not atual_user:
            escolhidas[key] = row
        elif row_user == atual_user and int(row.get("id") or 0) < int(atual.get("id") or 0):
            escolhidas[key] = row
    out = list(escolhidas.values())
    out.sort(key=lambda r: (str(r.get("tipo") or ""), str(r.get("nome") or "").lower(), int(r.get("id") or 0)))
    return out


def _fetch_subcategorias_visiveis(conn: sqlite3.Connection, uid: int, categorias_visiveis: Optional[List[Dict[str, Any]]] = None) -> Dict[int, List[Dict[str, Any]]]:
    categorias_visiveis = categorias_visiveis or _fetch_categorias_visiveis(conn, uid)
    cats_by_id = {int(c["id"]): dict(c) for c in categorias_visiveis}
    if not cats_by_id:
        return {}

    rows = [dict(r) for r in conn.execute(
        """SELECT s.id, s.nome, s.id_categoria, s.usuario_id, c.nome AS cat_nome, c.tipo AS cat_tipo
               FROM subcategorias s
               JOIN categorias c ON c.id = s.id_categoria
              WHERE (s.usuario_id = ? OR s.usuario_id IS NULL)
                AND COALESCE(s.ativo,1)=1
                AND COALESCE(c.ativo,1)=1
           ORDER BY c.nome, s.nome, s.id""",
        (uid,),
    ).fetchall()]
    escolhidas: Dict[Tuple[int, str], Dict[str, Any]] = {}
    for row in rows:
        cat_id = int(row.get("id_categoria") or 0)
        if cat_id not in cats_by_id:
            continue
        _, _, nome_key = subcategory_match_key(row.get("cat_tipo"), row.get("cat_nome"), row.get("nome"))
        key = (cat_id, nome_key)
        row["nome"] = canonicalize_subcategory_name(row.get("cat_tipo"), row.get("cat_nome"), row.get("nome")) or (row.get("nome") or "")
        atual = escolhidas.get(key)
        if atual is None:
            escolhidas[key] = row
            continue
        atual_user = int(atual.get("usuario_id") or 0) == uid
        row_user = int(row.get("usuario_id") or 0) == uid
        if row_user and not atual_user:
            escolhidas[key] = row
        elif row_user == atual_user and int(row.get("id") or 0) < int(atual.get("id") or 0):
            escolhidas[key] = row

    subs_by_cat: Dict[int, List[Dict[str, Any]]] = {}
    for row in escolhidas.values():
        cat_id = int(row.get("id_categoria") or 0)
        subs_by_cat.setdefault(cat_id, []).append({
            "id": int(row["id"]),
            "nome": row.get("nome") or "",
            "id_categoria": cat_id,
            "usuario_id": row.get("usuario_id"),
            "cat_nome": row.get("cat_nome") or "",
            "tipo": row.get("cat_tipo") or "",
        })
    for itens in subs_by_cat.values():
        itens.sort(key=lambda r: (str(r.get("nome") or "").lower(), int(r.get("id") or 0)))
    return subs_by_cat


def _fetch_categorias_com_subs(conn: sqlite3.Connection, uid: int) -> List[Dict[str, Any]]:
    cats = _fetch_categorias_visiveis(conn, uid)
    subs_by_cat = _fetch_subcategorias_visiveis(conn, uid, cats)
    return [{"id": int(c["id"]), "nome": c["nome"], "tipo": c["tipo"], "subs": subs_by_cat.get(int(c["id"]), [])} for c in cats]

def _validar_categoria_subcategoria(conn: sqlite3.Connection, uid: int, id_categoria_raw: Any, id_subcategoria_raw: Any) -> Tuple[Optional[int], Optional[int]]:
    try:
        cid = int(id_categoria_raw) if id_categoria_raw not in (None, '', 'None') else None
    except Exception as _e:
        _log.debug("[common] _validar_categoria id_categoria_raw=%r: %s", id_categoria_raw, _e)
        cid = None

    if cid is None:
        return None, None

    cat = conn.execute(
        "SELECT id FROM categorias WHERE id = ? AND (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1",
        (cid, uid),
    ).fetchone()
    if not cat:
        return None, None

    try:
        sid = int(id_subcategoria_raw) if id_subcategoria_raw not in (None, '', 'None') else None
    except Exception as _e:
        _log.debug("[common] _validar_categoria id_subcategoria_raw=%r: %s", id_subcategoria_raw, _e)
        sid = None

    if sid is None:
        return cid, None

    sub = conn.execute(
        """
        SELECT s.id
          FROM subcategorias s
          JOIN categorias c ON c.id = s.id_categoria
         WHERE s.id = ?
           AND s.id_categoria = ?
           AND (s.usuario_id = ? OR s.usuario_id IS NULL)
           AND COALESCE(s.ativo,1)=1
           AND COALESCE(c.ativo,1)=1
        """,
        (sid, cid, uid),
    ).fetchone()

    return (cid, sid) if sub else (cid, None)


def _fetch_orcamentos_map(conn: sqlite3.Connection, uid: int, ano_mes: str) -> Dict[Tuple[int, Optional[int]], float]:
    rows = conn.execute("SELECT id_categoria, id_subcategoria, valor FROM orcamentos WHERE usuario_id = ? AND ano_mes = ?", (uid, ano_mes)).fetchall()
    return {
        (int(r["id_categoria"]), int(r["id_subcategoria"]) if r["id_subcategoria"] is not None else None): _centavos_to_reais(r["valor"], 0.0)
        for r in rows
    }

def _fetch_realizado_map(conn: sqlite3.Connection, uid: int, ano_mes: str, incluir_pendentes: bool, casa_id: Optional[str]) -> Dict[Tuple[int, Optional[int]], float]:
    lanc_cols = _ensure_runtime_schema_common(
        conn,
        "common:_fetch_realizado_map",
        table="lancamentos",
        required=["realizado", "data_pagamento", "compartilhada", "casa_id"],
    )
    realizado_expr = _sql_col_common(None, lanc_cols, "realizado", "'SIM'")
    data_pag_expr = _sql_col_common(None, lanc_cols, "data_pagamento", "NULL")
    compartilhada_expr = _sql_col_common(None, lanc_cols, "compartilhada", "0")
    casa_expr = _sql_col_common(None, lanc_cols, "casa_id", "NULL")

    extra = "" if incluir_pendentes else f" AND COALESCE({realizado_expr},'SIM') = 'SIM' "
    if casa_id:
        where = f"(usuario_id = ? OR ({compartilhada_expr} = 1 AND {casa_expr} = ?))"
        params = (uid, casa_id, ano_mes)
    else:
        where = "usuario_id = ?"
        params = (uid, ano_mes)

    # FIX: usa COALESCE(data_pagamento, data_competencia) para consistência com
    # ai_services.py — ambos devem referenciar o mesmo mês de competência efetiva
    rows = conn.execute(
        f"SELECT id_categoria, id_subcategoria, SUM(valor) AS total FROM lancamentos "
        f"WHERE {where} AND id_categoria IS NOT NULL "
        f"AND strftime('%Y-%m', COALESCE({data_pag_expr}, data_competencia)) = ? {extra} "
        f"GROUP BY id_categoria, id_subcategoria",
        params
    ).fetchall()

    cat_tipos = {int(r["id"]): r["tipo"] for r in conn.execute("SELECT id, tipo FROM categorias WHERE (usuario_id = ? OR usuario_id IS NULL)", (uid,)).fetchall()}

    out: Dict[Tuple[int, Optional[int]], float] = {}
    for r in rows:
        cid = int(r["id_categoria"])
        sid = int(r["id_subcategoria"]) if r["id_subcategoria"] is not None else None
        total_cent = int(r["total"] or 0)
        total = _centavos_to_reais(total_cent, 0.0)
        out[(cid, sid)] = abs(total) if cat_tipos.get(cid) == "Despesa" else total
    return out

def _orcamento_total_por_categoria(categorias: List[Dict[str, Any]], orc_map: Dict[Tuple[int, Optional[int]], float]) -> Dict[int, float]:
    out = {}
    for c in categorias:
        cid = int(c["id"])
        sub_ids = [int(s["id"]) for s in c.get("subs", [])]
        subs_vals = [float(orc_map.get((cid, sid), 0.0)) for sid in sub_ids]
        
        # BUGFIX: Somar o orçamento genérico da categoria com os orçamentos específicos das subcategorias
        out[cid] = float(orc_map.get((cid, None), 0.0)) + sum(subs_vals)
    return out

def _inserir_lancamento(conn, usuario_id, valor_centavos, descricao, cliente_fornecedor, id_categoria, id_subcategoria, meio_pagamento, data_competencia, vencimento, data_pagamento, realizado, compartilhada=0, grupo_parcelas=None, parcela_atual=None, parcelas_total=None, notas=None, tags=None):
    _ensure_runtime_schema_common(
        conn,
        "common:_inserir_lancamento",
        table="lancamentos",
        required=["cliente_fornecedor", "ano_mes_fatura", "ano_mes_ciclo", "vencimento", "data_pagamento", "realizado", "compartilhada", "parcelas", "grupo_parcelas", "parcela_atual", "parcelas_total", "notas", "tags", "fingerprint", "casa_id"],
    )
    cartao_id = _cartao_id_from_meio(meio_pagamento)
    # BUG-012 FIX: para cartão, o sistema mantém realizado=NAO por padrão,
    # mas preserva data_pagamento se o chamador a informou explicitamente
    # (ex: lançamento retroativo de cartão já pago).
    if cartao_id and str(realizado or "SIM").upper() != "NAO":
        realizado = "NAO"
        # Só descarta data_pagamento se não foi fornecida explicitamente
        if not data_pagamento:
            data_pagamento = None
    ano_mes_fatura = None
    ano_mes_ciclo = None
    if cartao_id:
        try:
            c = conn.execute("SELECT dia_fechamento, dia_vencimento FROM cartoes WHERE id = ?", (cartao_id,)).fetchone()
            if c:
                dcomp = _safe_ymd(data_competencia)
                ano_mes_fatura = _calcular_ano_mes_fatura(dcomp, int(c["dia_fechamento"] or 1), int(c["dia_vencimento"] or 10))
                ano_mes_ciclo = _calcular_ano_mes_ciclo(dcomp, int(c["dia_fechamento"] or 1))
                # Fix vencimento: sempre deriva do dia_vencimento do cartão,
                # ignorando qualquer valor passado pelo chamador
                try:
                    _cycle = _card_cycle_info(ano_mes_fatura, int(c["dia_fechamento"] or 1), int(c["dia_vencimento"] or 10))
                    vencimento = _cycle["data_vencimento"]
                except Exception as _ev:
                    _log.warning("[common] vencimento cartão fallback: %s", _ev)
        except Exception as _e:
            _log.warning("[common] ciclo fatura fallback: %s", _e)
            ano_mes_fatura = _ym_from_date(data_competencia)
            ano_mes_ciclo = _ym_from_date(data_competencia)

    casa_id = None
    try:
        if int(compartilhada or 0) == 1:
            r = conn.execute("SELECT casa_id FROM usuarios WHERE id = ?", (usuario_id,)).fetchone()
            if r and r["casa_id"]:
                casa_id = str(r["casa_id"])
    except Exception as _e:
        _log.warning("[common] Erro ao buscar casa_id para uid=%s: %s", usuario_id, _e)
        casa_id = None

    fp = _fingerprint(usuario_id, meio_pagamento or "", _safe_ymd(data_competencia) or "", int(valor_centavos or 0), descricao or "")
    cur = conn.execute(
        """
        INSERT INTO lancamentos
            (usuario_id, casa_id, valor, descricao, cliente_fornecedor, id_categoria, id_subcategoria, meio_pagamento, ano_mes_fatura, ano_mes_ciclo,
             data_competencia, vencimento, data_pagamento, realizado, compartilhada, parcelas, grupo_parcelas, parcela_atual, parcelas_total, notas, tags, fingerprint)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (usuario_id, casa_id, int(valor_centavos or 0), descricao, cliente_fornecedor, id_categoria, id_subcategoria, meio_pagamento, ano_mes_fatura, ano_mes_ciclo, data_competencia, vencimento, data_pagamento, realizado, compartilhada, parcelas_total or 1, grupo_parcelas, parcela_atual, parcelas_total, notas, tags, fp)
    )
    lanc_id = int(cur.lastrowid)

    conta_id = _conta_id_from_meio(meio_pagamento)
    if conta_id and (realizado or "SIM") == "SIM":
        _ajustar_saldo_conta(conn, conta_id, int(valor_centavos or 0), usuario_id)

    return lanc_id

def _ajustar_saldo_por_edicao_lancamento(conn: sqlite3.Connection, usuario_id: int, lanc_antigo: sqlite3.Row, meio_novo: str, valor_novo_cent: int, realizado_novo: str) -> None:
    def _efeito(meio: Any, realizado: Any, valor: Any) -> Tuple[Optional[int], int]:
        conta_id = _conta_id_from_meio(str(meio or ""))
        if conta_id and str(realizado or "SIM").upper() == "SIM":
            try:
                return conta_id, int(valor or 0)
            except Exception as _e:
                _log.warning("[common] saldo conta fallback: %s", _e)
                return conta_id, 0
        return None, 0

    conta_old, val_old = _efeito(lanc_antigo["meio_pagamento"], lanc_antigo["realizado"], lanc_antigo["valor"])
    conta_new, val_new = _efeito(meio_novo, realizado_novo, valor_novo_cent)

    if conta_old:
        _ajustar_saldo_conta(conn, int(conta_old), -int(val_old), usuario_id)

    if conta_new:
        _ajustar_saldo_conta(conn, int(conta_new), +int(val_new), usuario_id)

def _date_for_ano_mes_dia(ano_mes: str, dia: int) -> str:
    y, m = (int(x) for x in ano_mes.split("-"))
    dia_ok = max(1, min(int(dia), _month_last_day(y, m)))
    return f"{y:04d}-{m:02d}-{dia_ok:02d}"

def _ym_to_year_month(ano_mes: str) -> Tuple[int, int]:
    y, m = (int(x) for x in ano_mes.split("-"))
    return y, m

def _card_cycle_info(ano_mes_fatura: str, dia_fechamento: int, dia_vencimento: int) -> Dict[str, str]:
    y_due, m_due = _ym_to_year_month(ano_mes_fatura)
    dia_fechamento = int(dia_fechamento or 1)
    dia_vencimento = int(dia_vencimento or 10)

    due_day = min(dia_vencimento, _month_last_day(y_due, m_due))
    dt_venc = date(y_due, m_due, due_day)

    if dia_vencimento > dia_fechamento:
        y_close, m_close = y_due, m_due
    else:
        y_close, m_close = _ym_add(y_due, m_due, -1)

    close_day = min(dia_fechamento, _month_last_day(y_close, m_close))
    dt_fech = date(y_close, m_close, close_day)

    y_prev, m_prev = _ym_add(y_close, m_close, -1)
    prev_day = min(dia_fechamento, _month_last_day(y_prev, m_prev))
    dt_prev_fech = date(y_prev, m_prev, prev_day)

    dt_ini = dt_prev_fech + timedelta(days=1)
    dt_fim = dt_fech

    return {
        "periodo_inicio": dt_ini.strftime("%Y-%m-%d"),
        "periodo_fim": dt_fim.strftime("%Y-%m-%d"),
        "data_fechamento": dt_fech.strftime("%Y-%m-%d"),
        "data_vencimento": dt_venc.strftime("%Y-%m-%d"),
    }

def reconciliar_debitos_automaticos(conn: sqlite3.Connection, usuario_id: int) -> int:
    """
    BUG-004 FIX: Reconcilia lançamentos recorrentes com débito automático que foram gerados
    para datas futuras e ainda não foram marcados como realizados, mas cujas datas de competência
    já passaram ou chegaram hoje.

    Lógica:
      - Busca lançamentos com realizado='NAO', recorrente=1, meio != cartao_*, data_competencia <= hoje
        cujo recorrente-pai tem debito_automatico=1.
      - Para cada um: marca realizado='SIM', data_pagamento=data_competencia e ajusta saldo da conta.

    Retorna o número de lançamentos reconciliados.
    """
    import logging as _logging
    _log = _logging.getLogger(__name__)
    hoje_str = date.today().strftime("%Y-%m-%d")
    reconciliados = 0
    try:
        pendentes = conn.execute(
            "SELECT l.id, l.valor, l.meio_pagamento, l.data_competencia "
            "FROM lancamentos l "
            "JOIN recorrentes r ON r.usuario_id = l.usuario_id "
            "  AND l.tags LIKE '%débito automático%' "
            "WHERE l.usuario_id = ? "
            "  AND COALESCE(l.realizado,'NAO') = 'NAO' "
            "  AND COALESCE(l.recorrente, 0) = 1 "
            "  AND COALESCE(l.meio_pagamento,'') NOT LIKE 'cartao_%' "
            "  AND date(l.data_competencia) <= date(?) "
            "  AND COALESCE(r.debito_automatico, 0) = 1 "
            "  AND r.ativo = 1 "
            "GROUP BY l.id",
            (usuario_id, hoje_str),
        ).fetchall()
        for lanc in pendentes:
            try:
                meio = str(lanc["meio_pagamento"] or "")
                data_pag = str(lanc["data_competencia"] or hoje_str)[:10]
                if meio.startswith("conta_"):
                    from services import _conta_id_from_meio, _ajustar_saldo_conta
                    cid = _conta_id_from_meio(meio)
                    if cid:
                        _ajustar_saldo_conta(conn, cid, int(lanc["valor"] or 0), usuario_id)
                conn.execute(
                    "UPDATE lancamentos SET realizado='SIM', data_pagamento=? WHERE id=? AND usuario_id=?",
                    (data_pag, int(lanc["id"]), usuario_id),
                )
                reconciliados += 1
            except Exception as _ex:
                _log.warning("[reconciliar_debitos] Falha no lancamento id=%s: %s", lanc["id"], _ex)
    except Exception as _e:
        _log.warning("[reconciliar_debitos] Erro geral uid=%s: %s", usuario_id, _e)
    return reconciliados


def gerar_recorrentes_do_mes(conn: sqlite3.Connection, usuario_id: int, ano_mes: str) -> int:
    _ensure_runtime_schema_common(conn, "common:gerar_recorrentes:lancamentos", table="lancamentos", required=["realizado", "data_pagamento", "recorrente", "periodicidade", "tags"])
    _ensure_runtime_schema_common(conn, "common:gerar_recorrentes:recorrentes", table="recorrentes", required=["ativo", "debito_automatico", "frequencia", "dia_semana", "mes_vencimento"])
    """
    Gera lançamentos recorrentes para o mês dado.
    NOVO-RECORR-001 (v50): suporte completo a frequências mensal, semanal e anual.

    Frequências:
      - mensal (padrão): 1 lançamento por mês no dia_vencimento
      - semanal: 1 lançamento por semana, no dia_semana (0=seg..6=dom)
      - anual: 1 lançamento por ano, apenas no mês mes_vencimento, no dia_vencimento
    """
    import logging as _logging
    _log = _logging.getLogger(__name__)

    # BUG-004 FIX: reconcilia debitos automaticos cujas datas ja chegaram
    try:
        _rec = reconciliar_debitos_automaticos(conn, usuario_id)
        if _rec:
            _log.info("[gerar_recorrentes] %d debito(s) automatico(s) reconciliado(s) uid=%s", _rec, usuario_id)
    except Exception as _re:
        _log.warning("[gerar_recorrentes] reconciliar_debitos falhou uid=%s: %s", usuario_id, _re)

    recs = conn.execute("SELECT * FROM recorrentes WHERE usuario_id = ? AND ativo = 1", (usuario_id,)).fetchall()
    criados = 0
    hoje_str = date.today().strftime("%Y-%m-%d")
    y, m = (int(x) for x in ano_mes.split("-"))

    def _criar_lancamento_rec(r, data_comp: str, chave_uniq: str) -> bool:
        """Cria um lançamento recorrente e registra em recorrentes_execucoes. Retorna True se criado."""
        nonlocal criados
        existe = conn.execute(
            "SELECT 1 FROM recorrentes_execucoes WHERE recorrente_id = ? AND ano_mes = ? AND usuario_id = ?",
            (r["id"], chave_uniq, usuario_id)
        ).fetchone()
        if existe:
            return False

        valor = _normalizar_valor_por_categoria(conn, r["id_categoria"], int(r["valor"] or 0))
        meio = str(r["meio_pagamento"] or "")
        debito_auto = int(r["debito_automatico"] or 0) if "debito_automatico" in r.keys() else 0

        if debito_auto and not meio.startswith("cartao_") and data_comp <= hoje_str:
            realizado, data_pag = "SIM", data_comp
        else:
            realizado, data_pag = "NAO", None

        lanc_id = _inserir_lancamento(
            conn=conn, usuario_id=usuario_id, valor_centavos=valor, descricao=f"[REC] {r['descricao']}",
            cliente_fornecedor=None,
            id_categoria=r["id_categoria"], id_subcategoria=r["id_subcategoria"], meio_pagamento=meio,
            data_competencia=data_comp, vencimento=None, data_pagamento=data_pag,
            realizado=realizado, compartilhada=0, parcelas_total=1
        )
        try:
            tags_base = "débito automático" if debito_auto else "recorrência"
            conn.execute(
                "UPDATE lancamentos SET recorrente=1, periodicidade=?, tags=TRIM(COALESCE(tags,'') || CASE WHEN COALESCE(tags,'')='' THEN ? ELSE ', ' || ? END, ', ') WHERE id=? AND usuario_id=?",
                (frequencia, tags_base, tags_base, lanc_id, usuario_id),
            )
        except Exception:
            pass
        try:
            conn.execute(
                "INSERT OR IGNORE INTO recorrentes_execucoes (recorrente_id, ano_mes, lancamento_id, usuario_id) VALUES (?, ?, ?, ?)",
                (r["id"], chave_uniq, lanc_id, usuario_id)
            )
            if conn.execute("SELECT changes() AS c").fetchone()["c"] == 0:
                _log.warning("[Recorrentes] Colisão para recorrente_id=%s chave=%s uid=%s — revertendo.", r["id"], chave_uniq, usuario_id)
                if meio.startswith("conta_") and realizado == "SIM":
                    from services import _conta_id_from_meio, _ajustar_saldo_conta
                    cid = _conta_id_from_meio(meio)
                    if cid:
                        _ajustar_saldo_conta(conn, cid, -int(valor or 0), usuario_id)
                conn.execute("DELETE FROM lancamentos WHERE id = ?", (lanc_id,))
                return False
        except sqlite3.IntegrityError:
            _log.warning("[Recorrentes] IntegrityError para recorrente_id=%s chave=%s uid=%s — revertendo.", r["id"], chave_uniq, usuario_id)
            if meio.startswith("conta_") and realizado == "SIM":
                from services import _conta_id_from_meio, _ajustar_saldo_conta
                cid = _conta_id_from_meio(meio)
                if cid:
                    _ajustar_saldo_conta(conn, cid, -int(valor or 0), usuario_id)
            conn.execute("DELETE FROM lancamentos WHERE id = ?", (lanc_id,))
            return False
        criados += 1
        return True

    for r in recs:
        try:
            frequencia = (r["frequencia"] if "frequencia" in r.keys() else None) or "mensal"
            frequencia = frequencia.lower().strip()

            if frequencia == "mensal":
                # Comportamento original: 1 lançamento no dia_vencimento
                dia_ok = max(1, min(int(r["dia_vencimento"] or 1), calendar.monthrange(y, m)[1]))
                data_comp = f"{y:04d}-{m:02d}-{dia_ok:02d}"
                _criar_lancamento_rec(r, data_comp, ano_mes)

            elif frequencia == "anual":
                # Apenas no mês especificado (mes_vencimento); usa dia_vencimento como dia
                mes_alvo = int(r["mes_vencimento"] or 1) if "mes_vencimento" in r.keys() else 1
                if m != mes_alvo:
                    continue  # Não é o mês correto para esta recorrência anual
                dia_ok = max(1, min(int(r["dia_vencimento"] or 1), calendar.monthrange(y, m)[1]))
                data_comp = f"{y:04d}-{m:02d}-{dia_ok:02d}"
                chave = f"{y}-{m:02d}"  # Chave única anual
                _criar_lancamento_rec(r, data_comp, chave)

            elif frequencia == "semanal":
                # Gera 1 lançamento por ocorrência do dia_semana no mês
                # dia_semana: 0=Segunda, 1=Terça, ..., 6=Domingo
                dia_alvo = int(r["dia_semana"] if ("dia_semana" in r.keys() and r["dia_semana"] is not None) else 0)
                dia_alvo = max(0, min(dia_alvo, 6))
                dias_no_mes = calendar.monthrange(y, m)[1]
                ocorrencia = 0
                for d in range(1, dias_no_mes + 1):
                    data_d = date(y, m, d)
                    if data_d.weekday() == dia_alvo:
                        data_comp = data_d.strftime("%Y-%m-%d")
                        chave = f"{ano_mes}-W{ocorrencia}"  # Chave única por semana do mês
                        _criar_lancamento_rec(r, data_comp, chave)
                        ocorrencia += 1
        except Exception as _e:
            _log.error("[Recorrentes] Erro processando rec id=%s uid=%s: %s", r["id"], usuario_id, _e)

    return criados


# =============================================================================
# ROTAS PÚBLICAS E AUTENTICAÇÃO
# =============================================================================

def _balance_conta_ate(conn: sqlite3.Connection, uid: int, conta_id: int, ymd: str, casa_id: Optional[str] = None) -> int:
    ymd = _safe_ymd(ymd)
    conta = conn.execute("SELECT saldo_inicial FROM contas WHERE id = ? AND usuario_id = ?", (conta_id, uid)).fetchone()
    if not conta:
        return 0

    saldo = int(conta["saldo_inicial"] or 0)

    if casa_id:
        saldo += int(
            conn.execute(
                "SELECT COALESCE(SUM(valor),0) AS total "
                "FROM lancamentos "
                "WHERE (usuario_id = ? OR (compartilhada = 1 AND casa_id = ?)) "
                "AND meio_pagamento = ? "
                "AND COALESCE(realizado,'SIM') = 'SIM' "
                "AND date(COALESCE(data_pagamento, data_competencia)) <= date(?)",
                (uid, casa_id, f"conta_{conta_id}", ymd),
            ).fetchone()["total"]
            or 0
        )
    else:
        saldo += int(
            conn.execute(
                "SELECT COALESCE(SUM(valor),0) AS total "
                "FROM lancamentos "
                "WHERE usuario_id = ? "
                "AND meio_pagamento = ? "
                "AND COALESCE(realizado,'SIM') = 'SIM' "
                "AND date(COALESCE(data_pagamento, data_competencia)) <= date(?)",
                (uid, f"conta_{conta_id}", ymd),
            ).fetchone()["total"]
            or 0
        )

    saldo += int(
        conn.execute(
            "SELECT COALESCE(SUM(valor),0) AS total FROM transferencias "
            "WHERE usuario_id = ? AND conta_destino = ? AND date(data_competencia) <= date(?)",
            (uid, conta_id, ymd),
        ).fetchone()["total"]
        or 0
    )
    saldo -= int(
        conn.execute(
            "SELECT COALESCE(SUM(valor),0) AS total FROM transferencias "
            "WHERE usuario_id = ? AND conta_origem = ? AND date(data_competencia) <= date(?)",
            (uid, conta_id, ymd),
        ).fetchone()["total"]
        or 0
    )
    saldo -= int(
        conn.execute(
            "SELECT COALESCE(SUM(valor),0) AS total FROM pagamentos_fatura "
            "WHERE usuario_id = ? AND conta_id = ? AND date(data_pagamento) <= date(?)",
            (uid, conta_id, ymd),
        ).fetchone()["total"]
        or 0
    )
    return int(saldo)


# =============================================================================
# Segurança — Export XLSX (proteção contra formula injection)
# =============================================================================

_EXCEL_FORMULA_PREFIXES = ("=", "+", "-", "@")

def sanitize_excel_value(value: Any) -> Any:
    if isinstance(value, str) and value:
        if value[0] in _EXCEL_FORMULA_PREFIXES:
            return "'" + value
    return value

def sanitize_excel_dataframe(df: Any) -> Any:
    try:
        import pandas as pd
        if not isinstance(df, pd.DataFrame):
            return df
        out = df.copy()
        for col in out.columns:
            if out[col].dtype == object:
                out[col] = out[col].map(sanitize_excel_value)
        return out
    except Exception as _e:
        _log.warning("[common] sanitize_excel_dataframe falhou: %s", _e)
        return df


# ── v26: Auditoria ────────────────────────────────────────────────────────

def registrar_auditoria(conn, usuario_id: int, acao: str,
                        tabela: str = None, registro_id: int = None,
                        detalhes: str = None, request=None) -> None:
    ip = ua = None
    if request:
        try:
            ip = request.environ.get('HTTP_X_FORWARDED_FOR', request.remote_addr)
            ua = (request.headers.get('User-Agent') or '')[:200]
        except Exception:
            pass
    try:
        conn.execute(
            """INSERT INTO audit_log (usuario_id, acao, tabela, registro_id, detalhes, ip, user_agent)
               VALUES (?,?,?,?,?,?,?)""",
            (usuario_id, acao, tabela, registro_id, detalhes, ip, ua)
        )
    except Exception as _e:
        _log.warning("[common] registrar_auditoria uid=%s acao=%s: %s", usuario_id, acao, _e)


def criar_notificacao(conn, usuario_id: int, tipo: str,
                      titulo: str, mensagem: str, url: str = None) -> None:
    try:
        conn.execute(
            """INSERT INTO notificacoes (usuario_id, tipo, titulo, mensagem, url)
               VALUES (?,?,?,?,?)""",
            (usuario_id, tipo, titulo, mensagem, url)
        )
        conn.execute(
            """DELETE FROM notificacoes WHERE id NOT IN (
                SELECT id FROM notificacoes WHERE usuario_id=?
                ORDER BY criado_em DESC LIMIT 100
               ) AND usuario_id=?""",
            (usuario_id, usuario_id)
        )
    except Exception as _e:
        _log.warning("[common] criar_notificacao uid=%s tipo=%s: %s", usuario_id, tipo, _e)

# ---------------------------------------------------------------------------
# Mapeamento de ícones por categoria/subcategoria/meio de pagamento
# ---------------------------------------------------------------------------

_CAT_ICONS: dict = {
    # Receitas
    "salário": "💼", "freelance": "🖥️", "autônomo": "🖥️",
    "investimentos": "📈", "aluguéis": "🏠", "aluguel": "🏠",
    "benefícios": "🎁", "venda": "🏷️", "transferência": "🔄",
    "outras receitas": "💰",
    # Moradia
    "moradia": "🏠", "condomínio": "🏢", "iptu": "📋",
    "energia elétrica": "⚡", "água": "💧", "gás": "🔥",
    "internet": "🌐", "faxina": "🧹", "diarista": "🧹",
    "seguro residencial": "🔐", "manutenção": "🔧",
    # Alimentação
    "alimentação": "🛒", "supermercado": "🛒", "feira": "🥦",
    "padaria": "🥖", "açougue": "🥩", "peixaria": "🐟",
    "restaurante": "🍽️", "lanche": "🍔", "fast food": "🍔",
    "ifood": "🛵", "delivery": "🛵", "cafeteria": "☕",
    "bebidas": "🥤", "confeitaria": "🍰", "doces": "🍰",
    "restaurantes e alimentação fora": "🍽️",
    # Transporte
    "transporte": "🚗", "combustível": "⛽", "uber": "🚕",
    "99": "🚕", "ônibus": "🚌", "metrô": "🚇",
    "ipva": "📋", "seguro do carro": "🚘", "estacionamento": "🅿️",
    "pedágio": "🛣️", "multa": "🚨", "cnh": "🪪",
    # Saúde
    "saúde": "❤️", "plano de saúde": "❤️", "consulta médica": "👨‍⚕️",
    "dentista": "🦷", "farmácia": "💊", "exame": "🔬",
    "psicólogo": "🧠", "academia": "💪", "personal": "💪",
    "fisioterapia": "🩺", "óculos": "👓", "suplementos": "💊",
    # Educação
    "educação": "🎓", "faculdade": "🏛️", "curso": "📚",
    "escola": "🏫", "material escolar": "📏", "livros": "📖",
    "idioma": "🌍", "certificação": "🏅", "intercâmbio": "✈️",
    # Assinaturas
    "assinaturas e serviços digitais": "📱", "assinatura": "📱",
    "netflix": "🎬", "amazon prime": "📦", "disney+": "🏰",
    "spotify": "🎵", "youtube premium": "▶️", "microsoft 365": "💼",
    "adobe creative": "🎨", "apple tv+": "🍎", "hbo max": "📺",
    "max": "📺", "globoplay": "📺", "deezer": "🎵",
    "canva": "🎨", "github": "💻", "notion": "📝",
    "chatgpt": "🤖", "antivírus": "🛡️", "vpn": "🛡️",
    "duolingo": "🦜", "linkedin premium": "💼",
    # Lazer
    "lazer e entretenimento": "🎭", "cinema": "🎬", "teatro": "🎭",
    "shows": "🎸", "eventos": "🎪", "jogos": "🎮", "games": "🎮",
    "hobby": "🎯", "clube": "🏅",
    # Vestuário
    "vestuário": "👕", "roupas": "👔", "calçados": "👟", "acessórios": "👜",
    # Pets
    "pets": "🐾", "ração": "🦴", "veterinário": "🩺",
    "pet shop": "🐕", "banho e tosa": "🛁",
    # Filhos
    "filhos": "👶", "creche": "🏫", "fraldas": "👼",
    "brinquedos": "🧸", "babá": "👩‍🍼",
    # Beleza
    "beleza e cuidados pessoais": "💄", "cabelereiro": "✂️",
    "barbearia": "💈", "salão": "💅", "cosméticos": "💄",
    "perfumaria": "🌸", "spa": "💆",
    # Tecnologia
    "eletrônicos e tecnologia": "💻", "smartphone": "📱",
    "computador": "🖥️", "notebook": "💻", "software": "⚙️",
    # Impostos
    "impostos e taxas": "📋", "imposto de renda": "📋",
    "contador": "🧾", "mei": "🏢",
    # Seguros
    "seguros": "🛡️", "seguro de vida": "🛡️",
    "previdência": "🏦",
    # Dívidas
    "dívidas e financiamentos": "💳", "empréstimo": "💳",
    "consórcio": "🤝", "financiamento": "🏦",
    # Viagem
    "viagem": "✈️", "passagem aérea": "✈️", "hotel": "🏨",
    "airbnb": "🏡", "passeio turístico": "🗺️", "câmbio": "💱",
    # Casa
    "casa e manutenção": "🔧", "eletrodoméstico": "🏠",
    "móveis": "🛋️", "decoração": "🖼️", "reforma": "🔨",
    # Comunicação
    "comunicação": "📞", "plano de celular": "📱",
    "internet residencial": "🌐", "tv por assinatura": "📺",
    # Doações
    "doações e presentes": "🎁", "presente": "🎁", "doação": "🤲",
    "mesada": "👨‍👩‍👧",
    # Outras
    "outras despesas": "💸", "outros": "💸",
    # Meios de pagamento
    "pix": "🔑", "dinheiro": "💵", "conta_": "🏦", "cartao_": "💳",
}

def icone_categoria(nome: str) -> str:
    """Retorna emoji para o nome da categoria/subcategoria (case-insensitive, busca parcial)."""
    if not nome:
        return "💸"
    n = nome.lower().strip()
    if n in _CAT_ICONS:
        return _CAT_ICONS[n]
    for key, icon in _CAT_ICONS.items():
        if key in n or n in key:
            return icon
    return "💸"
