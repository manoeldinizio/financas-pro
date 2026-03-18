from __future__ import annotations


import logging
_log = logging.getLogger(__name__)
from datetime import datetime

from flask import Blueprint, render_template, request, send_file
from flask_login import current_user, login_required
from io import BytesIO

import pandas as pd
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from database import get_db_connection, _ensure_user_config, ensure_defensive_schema_compatibility, registrar_fallback_schema
from settings import APP_VERSION
from common import _visao_where, _fetch_categorias_com_subs, sanitize_excel_dataframe
from services import _centavos_to_reais, _add_months

bp = Blueprint("relatorio", __name__)


def _lancamentos_cols_relatorio(conn) -> set[str]:
    try:
        return {str(r["name"]) for r in conn.execute("PRAGMA table_info(lancamentos)").fetchall()}
    except Exception:
        return set()


def _expr_lanc_relatorio(cols: set[str], coluna: str, *, alias: str = "l", default_sql: str = "NULL") -> str:
    if coluna in cols:
        return f"{alias}.{coluna}"
    registrar_fallback_schema(
        f"relatorio:lancamentos:{coluna}",
        f"Fallback de schema antigo no relatório mensal: coluna ausente lancamentos.{coluna}; usando {default_sql}.",
    )
    return default_sql


def _pdf_relatorio_mensal(mes: str, total_receitas: float, total_despesas: float, saldo: float, taxa_poupanca: float, receitas: list, despesas: list, por_categoria: list) -> BytesIO:
    """Gera um PDF simples, organizado e legível (ReportLab)."""
    buff = BytesIO()
    c = canvas.Canvas(buff, pagesize=A4)
    w, h = A4

    def brl(v: float) -> str:
        try:
            s = f"{abs(float(v)):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
            return ("-" if float(v) < 0 else "") + "R$ " + s
        except Exception:
            _log.warning('[relatorio] Erro silencioso em: return (- if float(v) < 0 else ) + R$  + s')
            return "R$ 0,00"

    y = h - 18 * mm
    c.setFont("Helvetica-Bold", 16)
    c.drawString(18 * mm, y, "Relatório Mensal")
    c.setFont("Helvetica", 10)
    y -= 6 * mm
    c.drawString(18 * mm, y, f"Mês: {mes}")

    y -= 10 * mm
    c.setFont("Helvetica-Bold", 12)
    c.drawString(18 * mm, y, "Resumo")
    y -= 7 * mm
    c.setFont("Helvetica", 10)
    c.drawString(18 * mm, y, f"Receitas: {brl(total_receitas)}")
    y -= 5 * mm
    c.drawString(18 * mm, y, f"Despesas: {brl(total_despesas)}")
    y -= 5 * mm
    c.drawString(18 * mm, y, f"Saldo: {brl(saldo)}")
    y -= 5 * mm
    c.drawString(18 * mm, y, f"Taxa de poupança: {taxa_poupanca:.1f}%")

    # Categorias (top 10)
    y -= 10 * mm
    c.setFont("Helvetica-Bold", 12)
    c.drawString(18 * mm, y, "Top despesas por categoria")
    y -= 6 * mm
    c.setFont("Helvetica", 9)
    top = sorted(por_categoria or [], key=lambda x: float(x.get('valor') or 0), reverse=True)[:10]
    
    for item in top:
        # BUGFIX: Controle rigoroso de quebra de página
        if y < 30 * mm:
            c.showPage()
            y = h - 18 * mm
            c.setFont("Helvetica-Bold", 12)
            c.drawString(18 * mm, y, "Top despesas por categoria (cont.)")
            y -= 6 * mm
            c.setFont("Helvetica", 9)
        c.drawString(18 * mm, y, str(item.get('cat') or 'Sem categoria')[:45])
        c.drawRightString(w - 18 * mm, y, brl(float(item.get('valor') or 0)))
        y -= 4.5 * mm

    # Despesas (top 20)
    # BUGFIX: Respeita a altura do bloco anterior antes de imprimir o título
    if y < 40 * mm:
        c.showPage()
        y = h - 18 * mm
    else:
        y -= 8 * mm
        
    c.setFont("Helvetica-Bold", 12)
    c.drawString(18 * mm, y, "Despesas (últimas 20)")
    y -= 6 * mm
    c.setFont("Helvetica", 8.8)
    last = (despesas or [])[:20]
    
    for r in last:
        # BUGFIX: Controle de quebra de página
        if y < 20 * mm:
            c.showPage()
            y = h - 18 * mm
            c.setFont("Helvetica-Bold", 12)
            c.drawString(18 * mm, y, "Despesas (cont.)")
            y -= 6 * mm
            c.setFont("Helvetica", 8.8)
        dt = str(r.get('data_competencia') or '')
        desc = str(r.get('descricao') or '')
        meio = str(r.get('meio_nome') or r.get('meio_pagamento') or '')
        c.drawString(18 * mm, y, f"{dt}  {desc[:42]}")
        c.drawString(120 * mm, y, meio[:22])
        c.drawRightString(w - 18 * mm, y, brl(float(r.get('valor') or 0)))
        y -= 4.5 * mm

    c.showPage()
    c.save()
    buff.seek(0)
    return buff


@bp.route("/relatorio/mes", methods=["GET"])
@login_required
def relatorio_mes():
    uid = int(current_user.id)
    mes = (request.args.get("mes") or datetime.now().strftime("%Y-%m")).strip()

    with get_db_connection() as conn:
        ensure_defensive_schema_compatibility(conn)
        where_visao, params_visao, modo_casa, casa_id = _visao_where(conn, uid, alias="l")
        lanc_cols = _lancamentos_cols_relatorio(conn)
        cliente_expr = _expr_lanc_relatorio(lanc_cols, "cliente_fornecedor", alias="l", default_sql="NULL")
        realizado_expr = _expr_lanc_relatorio(lanc_cols, "realizado", alias="l", default_sql="'SIM'")
        data_pag_expr = _expr_lanc_relatorio(lanc_cols, "data_pagamento", alias="l", default_sql="l.data_competencia")

        # Receitas
        receitas_rows = conn.execute(
            f"SELECT l.descricao, {cliente_expr} AS cliente_fornecedor, c.nome AS cat_nome, s.nome AS sub_nome, "
            f"l.data_competencia, l.meio_pagamento, {realizado_expr} AS realizado, l.valor "
            f"FROM lancamentos l "
            f"LEFT JOIN categorias c ON l.id_categoria = c.id "
            f"LEFT JOIN subcategorias s ON l.id_subcategoria = s.id "
            f"WHERE {where_visao} AND strftime('%Y-%m', COALESCE({data_pag_expr}, l.data_competencia)) = ? AND l.valor > 0 "
            f"ORDER BY l.data_competencia DESC",
            (*params_visao, mes)
        ).fetchall()

        # Despesas
        despesas_rows = conn.execute(
            f"SELECT l.descricao, {cliente_expr} AS cliente_fornecedor, c.nome AS cat_nome, s.nome AS sub_nome, "
            f"l.data_competencia, l.meio_pagamento, {realizado_expr} AS realizado, l.valor "
            f"FROM lancamentos l "
            f"LEFT JOIN categorias c ON l.id_categoria = c.id "
            f"LEFT JOIN subcategorias s ON l.id_subcategoria = s.id "
            f"WHERE {where_visao} AND strftime('%Y-%m', COALESCE({data_pag_expr}, l.data_competencia)) = ? AND l.valor < 0 "
            f"ORDER BY l.data_competencia DESC",
            (*params_visao, mes)
        ).fetchall()

        contas_rows = conn.execute("SELECT id, nome FROM contas WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()
        cartoes_rows = conn.execute("SELECT id, nome FROM cartoes WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()
        contas_map = {f"conta_{c['id']}": c["nome"] for c in contas_rows}
        pix_map = {f"pix_{c['id']}": c["nome"] for c in contas_rows}
        cartoes_map = {f"cartao_{c['id']}": c["nome"] for c in cartoes_rows}

        def _meio_info(mp: str) -> tuple[str, str]:
            mp = str(mp or "")
            if mp.startswith("conta_"):
                return "Conta", contas_map.get(mp) or "Conta bancária"
            if mp.startswith("pix_"):
                return "Pix", pix_map.get(mp) or "Conta vinculada"
            if mp.startswith("cartao_"):
                return "Cartão", cartoes_map.get(mp) or "Cartão de crédito"
            if mp == "pix":
                return "Pix", "Pix"
            if mp == "dinheiro":
                return "Dinheiro", "Dinheiro"
            return "Outro", mp or "Não informado"

        receitas = []
        total_receitas = 0.0
        for r in receitas_rows:
            d = dict(r)
            d["valor"] = _centavos_to_reais(d.get("valor"), 0.0)
            d["meio_tipo"], d["meio_nome"] = _meio_info(d.get("meio_pagamento"))
            total_receitas += d["valor"]
            receitas.append(d)

        despesas = []
        total_despesas = 0.0
        for r in despesas_rows:
            d = dict(r)
            d["valor"] = abs(_centavos_to_reais(d.get("valor"), 0.0))
            d["meio_tipo"], d["meio_nome"] = _meio_info(d.get("meio_pagamento"))
            total_despesas += d["valor"]
            despesas.append(d)

        saldo = total_receitas - total_despesas
        taxa_poupanca = (saldo / total_receitas * 100.0) if total_receitas > 0 else 0.0

        cat_rows = conn.execute(
            f"SELECT c.nome AS cat_nome, COALESCE(SUM(l.valor), 0) AS total "
            f"FROM lancamentos l LEFT JOIN categorias c ON l.id_categoria = c.id "
            f"WHERE {where_visao} AND strftime('%Y-%m', COALESCE({data_pag_expr}, l.data_competencia)) = ? AND l.valor < 0 "
            f"GROUP BY l.id_categoria ORDER BY total ASC",
            (*params_visao, mes)
        ).fetchall()
        por_categoria = [
            {"cat": r["cat_nome"] or "Sem categoria", "valor": abs(_centavos_to_reais(r["total"], 0.0))}
            for r in cat_rows
        ]

        historico_meses = []
        for i in range(5, -1, -1):
            m_hist = _add_months(mes + "-01", -i)[:7]
            r_hist = conn.execute(
                f"SELECT COALESCE(SUM(l.valor),0) AS total FROM lancamentos l "
                f"WHERE {where_visao} AND strftime('%Y-%m', COALESCE({data_pag_expr}, l.data_competencia)) = ? AND l.valor > 0",
                (*params_visao, m_hist)
            ).fetchone()
            d_hist = conn.execute(
                f"SELECT COALESCE(SUM(l.valor),0) AS total FROM lancamentos l "
                f"WHERE {where_visao} AND strftime('%Y-%m', COALESCE({data_pag_expr}, l.data_competencia)) = ? AND l.valor < 0",
                (*params_visao, m_hist)
            ).fetchone()
            historico_meses.append({
                "mes": m_hist,
                "receitas": _centavos_to_reais(r_hist["total"], 0.0),
                "despesas": abs(_centavos_to_reais(d_hist["total"], 0.0)),
            })

        contas = conn.execute("SELECT nome, saldo_atual FROM contas WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()
        contas_view = [{"nome": c["nome"], "saldo": _centavos_to_reais(c["saldo_atual"], 0.0)} for c in contas]

        export = (request.args.get("export") or "").strip().lower()
        if export in ("pdf", "xlsx"):
            if export == "pdf":
                try:
                    pdf = _pdf_relatorio_mensal(mes, total_receitas, total_despesas, saldo, taxa_poupanca, receitas, despesas, por_categoria)
                    return send_file(pdf, as_attachment=True, download_name=f"Relatorio_{mes}.pdf", mimetype="application/pdf")
                except Exception as e:
                    from flask import abort
                    logging.getLogger(__name__).error("Erro ao gerar PDF: %s", e)
                    abort(500)

            df_receitas = sanitize_excel_dataframe(pd.DataFrame(receitas))
            df_despesas = sanitize_excel_dataframe(pd.DataFrame(despesas))
            df_por_categoria = sanitize_excel_dataframe(pd.DataFrame(por_categoria))

            out = BytesIO()
            with pd.ExcelWriter(out, engine="openpyxl") as writer:
                df_receitas.to_excel(writer, index=False, sheet_name="Receitas")
                df_despesas.to_excel(writer, index=False, sheet_name="Despesas")
                df_por_categoria.to_excel(writer, index=False, sheet_name="Por Categoria")
            out.seek(0)
            return send_file(out, as_attachment=True, download_name=f"Relatorio_{mes}.xlsx", mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

        return render_template(
            "relatorio_mes.html",
            mes=mes,
            receitas=receitas,
            despesas=despesas,
            total_receitas=total_receitas,
            total_despesas=total_despesas,
            saldo=saldo,
            taxa_poupanca=taxa_poupanca,
            por_categoria=por_categoria,
            historico_meses=historico_meses,
            contas=contas_view,
            app_version=APP_VERSION,
        )