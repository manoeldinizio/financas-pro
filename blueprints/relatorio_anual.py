from __future__ import annotations

import logging
_log = logging.getLogger(__name__)
from datetime import datetime
from flask import Blueprint, render_template, request, jsonify
from flask_login import current_user, login_required
from database import get_db_connection
from services import _centavos_to_reais
from financial_queries import serie_fluxo_ano, top_categorias_despesa, anos_disponiveis_lancamentos
from settings import APP_VERSION

bp = Blueprint("relatorio_anual", __name__)


@bp.route("/relatorio/anual")
@login_required
def relatorio_anual():
    uid = int(current_user.id)
    ano = int(request.args.get("ano") or datetime.now().year)
    with get_db_connection() as conn:
        serie = serie_fluxo_ano(conn, uid, ano, contexto="relatorio_anual:serie")
        meses_data = []
        meses_ativos = 0

        for idx, item in enumerate(serie, start=1):
            rec = _centavos_to_reais(item["entradas_cent"], 0.0)
            desp = _centavos_to_reais(item["saidas_cent"], 0.0)
            if rec > 0 or desp > 0:
                meses_ativos += 1
            meses_data.append({
                "mes": item["mes"],
                "mes_nome": ["Jan","Fev","Mar","Abr","Mai","Jun","Jul","Ago","Set","Out","Nov","Dez"][idx-1],
                "receitas": rec,
                "despesas": desp,
                "saldo": rec - desp,
            })

        top_cats = top_categorias_despesa(conn, uid, contexto="relatorio_anual:top_cats", ano=ano, limit=8)

        total_rec  = sum(m["receitas"] for m in meses_data)
        total_desp = sum(m["despesas"] for m in meses_data)
        saldo_anual = total_rec - total_desp

        divisor_media = max(1, meses_ativos if ano == datetime.now().year else 12)
        media_rec  = total_rec / divisor_media
        media_desp = total_desp / divisor_media
        taxa_poupanca_anual = (saldo_anual / total_rec * 100.0) if total_rec > 0 else 0.0

        anos_disponiveis = anos_disponiveis_lancamentos(conn, uid, contexto="relatorio_anual:anos")

    export = (request.args.get("export") or "").strip().lower()
    if export == "pdf":
        try:
            from io import BytesIO
            from flask import send_file
            from reportlab.lib.pagesizes import A4
            from reportlab.lib.units import mm
            from reportlab.pdfgen import canvas as rl_canvas

            buff = BytesIO()
            c = rl_canvas.Canvas(buff, pagesize=A4)
            w, h = A4

            def brl(v):
                try:
                    s = f"{abs(float(v)):,.2f}".replace(",","X").replace(".",",").replace("X",".")
                    return ("-" if float(v) < 0 else "") + "R$ " + s
                except (ValueError, TypeError):
                    _log.warning('[relatorio_anual] Erro silencioso em: return (- if float(v) < 0 else ) + R$  + s')
                    return "R$ 0,00"

            meses_pt = ["Jan","Fev","Mar","Abr","Mai","Jun","Jul","Ago","Set","Out","Nov","Dez"]
            y = h - 18*mm
            c.setFont("Helvetica-Bold", 16)
            c.drawString(18*mm, y, f"Relatório Anual — {ano}")
            y -= 8*mm
            c.setFont("Helvetica-Bold", 11)
            c.drawString(18*mm, y, "Resumo do Ano")
            y -= 6*mm
            c.setFont("Helvetica", 10)
            c.drawString(18*mm, y, f"Total Receitas: {brl(total_rec)}")
            y -= 5*mm
            c.drawString(18*mm, y, f"Total Despesas: {brl(total_desp)}")
            y -= 5*mm
            c.drawString(18*mm, y, f"Saldo Anual: {brl(saldo_anual)}")
            y -= 5*mm
            c.drawString(18*mm, y, f"Média Mensal Receitas: {brl(media_rec)}  |  Despesas: {brl(media_desp)}")
            y -= 5*mm
            c.drawString(18*mm, y, f"Taxa de Poupança Anual (Savings Rate): {taxa_poupanca_anual:.1f}%")

            y -= 10*mm
            c.setFont("Helvetica-Bold", 11)
            c.drawString(18*mm, y, "Evolução Mensal")
            y -= 6*mm
            c.setFont("Helvetica-Bold", 8)
            
            # Melhoria de Design: Títulos da tabela alinhados
            c.drawString(18*mm, y, "Mês")
            c.drawRightString(75*mm, y, "Receitas")
            c.drawRightString(115*mm, y, "Despesas")
            c.drawRightString(155*mm, y, "Saldo")
            y -= 1*mm
            c.line(18*mm, y, w-18*mm, y)
            y -= 4*mm
            c.setFont("Helvetica", 9)
            
            for i, m in enumerate(meses_data):
                if y < 25*mm:
                    c.showPage(); y = h - 18*mm
                    c.setFont("Helvetica", 9)
                s = m["receitas"] - m["despesas"]
                c.drawString(18*mm, y, meses_pt[i])
                
                # UX: Números alinhados à direita para melhor legibilidade
                c.drawRightString(75*mm, y, brl(m["receitas"]))
                c.drawRightString(115*mm, y, brl(m["despesas"]))
                c.drawRightString(155*mm, y, brl(s))
                y -= 5*mm

            if top_cats:
                y -= 6*mm
                c.setFont("Helvetica-Bold", 11)
                c.drawString(18*mm, y, "Top Categorias (Despesas)")
                y -= 6*mm
                c.setFont("Helvetica", 9)
                for r in top_cats:
                    if y < 20*mm:
                        c.showPage(); y = h - 18*mm; c.setFont("Helvetica", 9)
                    nome = str(r.get("cat") or "Sem categoria")[:50]
                    c.drawString(18*mm, y, nome)
                    c.drawRightString(w-18*mm, y, brl(abs(float(r.get("total_cent") or 0)) / 100))
                    y -= 5*mm

            c.showPage()
            c.save()
            buff.seek(0)
            return send_file(buff, as_attachment=True, download_name=f"Relatorio_Anual_{ano}.pdf", mimetype="application/pdf")
        except Exception as e:
            logging.getLogger(__name__).error("Erro ao gerar PDF anual: %s", e)
            from flask import abort
            abort(500)

    return render_template(
        "relatorio_anual.html",
        ano=ano,
        meses_data=meses_data,
        top_cats=[{"cat": r.get("cat"), "total": float(r.get("total_cent") or 0)} for r in top_cats],
        total_rec=total_rec,
        total_desp=total_desp,
        media_rec=media_rec,
        media_desp=media_desp,
        saldo_anual=saldo_anual,
        taxa_poupanca_anual=taxa_poupanca_anual,
        anos_disponiveis=anos_disponiveis,
        app_version=APP_VERSION,
    )