from __future__ import annotations

import logging
import sqlite3
from typing import Any, Dict, List, Optional, Sequence

from common import _lancamentos_sql_ctx, _visao_where

_log = logging.getLogger(__name__)


def resumo_fluxo_mes(
    conn: sqlite3.Connection,
    uid: int,
    mes_ref: str,
    *,
    contexto: str,
    alias: str = "l",
    extra_where_sql: str = "",
    extra_params: Sequence[Any] = (),
    somente_realizados: bool = False,
) -> Dict[str, int]:
    """Resume entradas/saídas do mês usando a referência efetiva defensiva."""
    _, lanc_expr = _lancamentos_sql_ctx(conn, contexto, alias=alias)
    where_sql, params, _, _ = _visao_where(conn, uid, alias=alias)
    filtro_realizado = f" AND COALESCE({lanc_expr['realizado']},'SIM') = 'SIM'" if somente_realizados else ""
    extra_sql = f" {extra_where_sql.strip()}" if extra_where_sql else ""
    row = conn.execute(
        f"""SELECT
                COALESCE(SUM(CASE WHEN {alias}.valor > 0 THEN {alias}.valor ELSE 0 END),0) AS entradas,
                COALESCE(SUM(CASE WHEN {alias}.valor < 0 THEN ABS({alias}.valor) ELSE 0 END),0) AS saidas,
                COUNT(*) AS qtd
               FROM lancamentos {alias}
              WHERE {where_sql}
                AND strftime('%Y-%m', {lanc_expr['date_ref']}) = ?{filtro_realizado}{extra_sql}""",
        [*params, mes_ref, *extra_params],
    ).fetchone()
    return {
        "entradas_cent": int((row or {"entradas": 0})["entradas"] or 0),
        "saidas_cent": int((row or {"saidas": 0})["saidas"] or 0),
        "qtd": int((row or {"qtd": 0})["qtd"] or 0),
    }


def resumo_fluxo_intervalo(
    conn: sqlite3.Connection,
    uid: int,
    data_ini: str,
    data_fim: str,
    *,
    contexto: str,
    alias: str = "l",
    somente_realizados: bool = False,
) -> Dict[str, int]:
    """Resume entradas/saídas no intervalo usando a data efetiva defensiva."""
    _, lanc_expr = _lancamentos_sql_ctx(conn, contexto, alias=alias)
    where_sql, params, _, _ = _visao_where(conn, uid, alias=alias)
    filtro_realizado = f" AND COALESCE({lanc_expr['realizado']},'SIM') = 'SIM'" if somente_realizados else ""
    row = conn.execute(
        f"""SELECT
                COALESCE(SUM(CASE WHEN {alias}.valor > 0 THEN {alias}.valor ELSE 0 END),0) AS entradas,
                COALESCE(SUM(CASE WHEN {alias}.valor < 0 THEN ABS({alias}.valor) ELSE 0 END),0) AS saidas,
                COUNT(*) AS qtd
               FROM lancamentos {alias}
              WHERE {where_sql}
                AND date({lanc_expr['date_ref']}) BETWEEN date(?) AND date(?){filtro_realizado}""",
        [*params, data_ini, data_fim],
    ).fetchone()
    return {
        "entradas_cent": int((row or {"entradas": 0})["entradas"] or 0),
        "saidas_cent": int((row or {"saidas": 0})["saidas"] or 0),
        "qtd": int((row or {"qtd": 0})["qtd"] or 0),
    }


def serie_fluxo_meses(
    conn: sqlite3.Connection,
    uid: int,
    meses_refs: Sequence[str],
    *,
    contexto: str,
    alias: str = "l",
    somente_realizados: bool = False,
) -> List[Dict[str, int | str]]:
    """Retorna o fluxo agregado dos meses informados, preservando a ordem de entrada."""
    meses = [str(m or "").strip()[:7] for m in meses_refs if str(m or "").strip()]
    if not meses:
        return []

    _, lanc_expr = _lancamentos_sql_ctx(conn, contexto, alias=alias)
    where_sql, params, _, _ = _visao_where(conn, uid, alias=alias)
    filtro_realizado = f" AND COALESCE({lanc_expr['realizado']},'SIM') = 'SIM'" if somente_realizados else ""
    placeholders = ", ".join(["?"] * len(meses))
    rows = conn.execute(
        f"""SELECT
                strftime('%Y-%m', {lanc_expr['date_ref']}) AS ym,
                COALESCE(SUM(CASE WHEN {alias}.valor > 0 THEN {alias}.valor ELSE 0 END),0) AS entradas,
                COALESCE(SUM(CASE WHEN {alias}.valor < 0 THEN ABS({alias}.valor) ELSE 0 END),0) AS saidas,
                COUNT(*) AS qtd
               FROM lancamentos {alias}
              WHERE {where_sql}
                AND strftime('%Y-%m', {lanc_expr['date_ref']}) IN ({placeholders}){filtro_realizado}
           GROUP BY ym""",
        [*params, *meses],
    ).fetchall()
    mapa = {
        str(r["ym"] or ""): {
            "entradas_cent": int(r["entradas"] or 0),
            "saidas_cent": int(r["saidas"] or 0),
            "qtd": int(r["qtd"] or 0),
        }
        for r in rows
    }
    return [
        {
            "mes": ym,
            "entradas_cent": int(mapa.get(ym, {}).get("entradas_cent", 0)),
            "saidas_cent": int(mapa.get(ym, {}).get("saidas_cent", 0)),
            "qtd": int(mapa.get(ym, {}).get("qtd", 0)),
        }
        for ym in meses
    ]


def serie_fluxo_ano(
    conn: sqlite3.Connection,
    uid: int,
    ano: int,
    *,
    contexto: str,
    alias: str = "l",
    somente_realizados: bool = False,
) -> List[Dict[str, int | str]]:
    """Retorna o fluxo mensal agregado do ano, do mês 1 ao 12."""
    meses = [f"{ano}-{m:02d}" for m in range(1, 13)]
    return serie_fluxo_meses(
        conn,
        uid,
        meses,
        contexto=contexto,
        alias=alias,
        somente_realizados=somente_realizados,
    )


def top_categorias_despesa(
    conn: sqlite3.Connection,
    uid: int,
    *,
    contexto: str,
    mes_ref: Optional[str] = None,
    ano: Optional[int] = None,
    limit: Optional[int] = 8,
    alias: str = "l",
    somente_realizados: bool = False,
) -> List[Dict[str, Any]]:
    """Retorna ranking de categorias de despesa por mês ou ano."""
    _, lanc_expr = _lancamentos_sql_ctx(conn, contexto, alias=alias)
    where_sql, params, _, _ = _visao_where(conn, uid, alias=alias)
    filtro_periodo = ""
    filtro_params: List[Any] = []
    if mes_ref:
        filtro_periodo = f" AND strftime('%Y-%m', {lanc_expr['date_ref']}) = ?"
        filtro_params.append(mes_ref)
    elif ano is not None:
        filtro_periodo = f" AND strftime('%Y', {lanc_expr['date_ref']}) = ?"
        filtro_params.append(str(int(ano)))
    filtro_realizado = f" AND COALESCE({lanc_expr['realizado']},'SIM') = 'SIM'" if somente_realizados else ""
    limit_sql = ""
    limit_params: List[Any] = []
    if limit is not None:
        limit_sql = " LIMIT ?"
        limit_params.append(int(limit))
    rows = conn.execute(
        f"""SELECT {alias}.id_categoria AS id_categoria, c.nome AS cat, ABS(SUM({alias}.valor)) AS total
               FROM lancamentos {alias}
               LEFT JOIN categorias c ON c.id = {alias}.id_categoria
              WHERE {where_sql}{filtro_periodo}{filtro_realizado}
                AND {alias}.valor < 0
           GROUP BY {alias}.id_categoria, c.nome
           ORDER BY total DESC{limit_sql}""",
        [*params, *filtro_params, *limit_params],
    ).fetchall()
    return [
        {
            "id_categoria": int(r["id_categoria"]) if r["id_categoria"] not in (None, "") else None,
            "cat": r["cat"] or "Sem categoria",
            "nome": r["cat"] or "Sem categoria",
            "categoria": r["cat"] or "Sem categoria",
            "total_cent": int(r["total"] or 0),
        }
        for r in rows
    ]


def estatisticas_despesa_categorias_meses(
    conn: sqlite3.Connection,
    uid: int,
    meses_refs: Sequence[str],
    *,
    contexto: str,
    alias: str = "l",
    somente_realizados: bool = False,
) -> List[Dict[str, Any]]:
    """Consolida histórico e estatísticas por categoria para os meses informados."""
    meses = [str(m or "").strip()[:7] for m in meses_refs if str(m or "").strip()]
    if not meses:
        return []

    _, lanc_expr = _lancamentos_sql_ctx(conn, contexto, alias=alias)
    where_sql, params, _, _ = _visao_where(conn, uid, alias=alias)
    filtro_realizado = f" AND COALESCE({lanc_expr['realizado']},'SIM') = 'SIM'" if somente_realizados else ""
    placeholders = ", ".join(["?"] * len(meses))
    rows = conn.execute(
        f"""SELECT
                {alias}.id_categoria AS id_categoria,
                c.nome AS categoria,
                strftime('%Y-%m', {lanc_expr['date_ref']}) AS ym,
                ABS(SUM({alias}.valor)) AS total_cent
               FROM lancamentos {alias}
               LEFT JOIN categorias c ON c.id = {alias}.id_categoria
              WHERE {where_sql}
                AND strftime('%Y-%m', {lanc_expr['date_ref']}) IN ({placeholders})
                AND {alias}.valor < 0{filtro_realizado}
           GROUP BY {alias}.id_categoria, c.nome, ym
           ORDER BY total_cent DESC""",
        [*params, *meses],
    ).fetchall()

    agrupado: Dict[tuple[Any, str], Dict[str, Any]] = {}
    for r in rows:
        cat_id = int(r["id_categoria"]) if r["id_categoria"] not in (None, "") else None
        categoria = str(r["categoria"] or "Sem categoria")
        chave = (cat_id, categoria)
        item = agrupado.setdefault(
            chave,
            {
                "id_categoria": cat_id,
                "categoria": categoria,
                "meses_com_dados": 0,
                "media_mensal_cent": 0,
                "max_mes_cent": 0,
                "min_mes_cent": 0,
                "historico_cent": {},
            },
        )
        total_cent = int(r["total_cent"] or 0)
        ym = str(r["ym"] or "")
        item["historico_cent"][ym] = total_cent

    saida: List[Dict[str, Any]] = []
    for item in agrupado.values():
        valores = [int(v or 0) for v in item["historico_cent"].values()]
        if not valores:
            continue
        item["meses_com_dados"] = len(valores)
        item["media_mensal_cent"] = int(round(sum(valores) / len(valores)))
        item["max_mes_cent"] = max(valores)
        item["min_mes_cent"] = min(valores)
        saida.append(item)

    saida.sort(key=lambda r: (-int(r.get("media_mensal_cent") or 0), str(r.get("categoria") or "")))
    return saida


def anos_disponiveis_lancamentos(
    conn: sqlite3.Connection,
    uid: int,
    *,
    contexto: str,
    alias: str = "l",
) -> List[str]:
    _, lanc_expr = _lancamentos_sql_ctx(conn, contexto, alias=alias)
    where_sql, params, _, _ = _visao_where(conn, uid, alias=alias)
    rows = conn.execute(
        f"""SELECT DISTINCT strftime('%Y', {lanc_expr['date_ref']}) AS ano
               FROM lancamentos {alias}
              WHERE {where_sql}
           ORDER BY ano DESC""",
        params,
    ).fetchall()
    return [str(r["ano"]) for r in rows if r and r["ano"]]


def transacoes_recentes(
    conn: sqlite3.Connection,
    uid: int,
    *,
    contexto: str,
    limite: int = 10,
    desde: Optional[str] = None,
    alias: str = "l",
) -> List[Dict[str, Any]]:
    _, lanc_expr = _lancamentos_sql_ctx(conn, contexto, alias=alias)
    where_sql, params, _, _ = _visao_where(conn, uid, alias=alias)
    filtro_desde = f" AND date({lanc_expr['date_ref']}) >= date(?)" if desde else ""
    filtro_params: List[Any] = [desde] if desde else []
    rows = conn.execute(
        f"""SELECT {alias}.data_competencia, {alias}.descricao, {alias}.valor, c.nome AS categoria
               FROM lancamentos {alias}
               LEFT JOIN categorias c ON c.id = {alias}.id_categoria
              WHERE {where_sql}{filtro_desde}
           ORDER BY date({lanc_expr['date_ref']}) DESC, {alias}.id DESC
              LIMIT ?""",
        [*params, *filtro_params, int(limite)],
    ).fetchall()
    return [
        {
            "data": str(r["data_competencia"] or "")[:10],
            "descricao": str(r["descricao"] or ""),
            "valor_cent": int(r["valor"] or 0),
            "categoria": str(r["categoria"] or "Sem categoria"),
        }
        for r in rows
    ]


def media_movimento_3m(
    conn: sqlite3.Connection,
    uid: int,
    sinal: str,
    mes_ref: str,
    *,
    contexto: str,
    alias: str = "l",
    somente_realizados: bool = True,
) -> float:
    """Média dos últimos 3 meses de entradas ou saídas em reais."""
    from services import _add_months

    meses = [_add_months(mes_ref + "-01", -i)[:7] for i in range(0, 3)]
    _, lanc_expr = _lancamentos_sql_ctx(conn, contexto, alias=alias)
    where_sql, params, _, _ = _visao_where(conn, uid, alias=alias)
    filtro_sinal = f"{alias}.valor > 0" if sinal == "entrada" else f"{alias}.valor < 0"
    filtro_realizado = f" AND COALESCE({lanc_expr['realizado']},'SIM') = 'SIM'" if somente_realizados else ""
    placeholders = ", ".join(["?"] * len(meses))
    rows = conn.execute(
        f"""SELECT strftime('%Y-%m', {lanc_expr['date_ref']}) AS ym,
                      COALESCE(SUM(ABS({alias}.valor)),0) AS total
                 FROM lancamentos {alias}
                WHERE {where_sql}
                  AND {filtro_sinal}{filtro_realizado}
                  AND strftime('%Y-%m', {lanc_expr['date_ref']}) IN ({placeholders})
             GROUP BY ym""",
        [*params, *meses],
    ).fetchall()
    mapa = {str(r["ym"]): (float(r["total"] or 0) / 100.0) for r in rows}
    return round(sum(float(mapa.get(m, 0.0) or 0.0) for m in meses) / 3.0, 2)
