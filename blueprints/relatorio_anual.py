from __future__ import annotations

_log = logging.getLogger(__name__)
import logging
from datetime import datetime
from flask import Blueprint, render_template, request, jsonify
from flask_login import current_user, login_required
from database import get_db_connection
from common import _visao_where
from services import _centavos_to_reais
from settings import APP_VERSION

bp = Blueprint("relatorio_anual", __name__)


@bp.route("/relatorio/anual")
@login_required
def relatorio_anual():
    uid = int(current_user.id)
    ano = int(request.args.get("ano") or datetime.now().year)
    with get_db_connection() as conn:
        # BUGFIX: Forçando o uso do alias "l" em todas as queries para evitar erros de ambiguidade
        where_sql, params, _, _ = _visao_where(conn, uid, alias="l")
        
        # Dados mensais do ano
        meses_data = []
        meses_ativos = 0
        
        for m in range(1, 13):
            mes_ym = f"{ano}-{m:02d}"
            row = conn.execute(
                f"""SELECT
                    COALESCE(SUM(CASE WHEN l.valor > 0 THEN l.valor ELSE 0 END),0) AS rec,
                    COALESCE(SUM(CASE WHEN l.valor < 0 THEN ABS(l.valor) ELSE 0 END),0) AS desp
                   FROM lancamentos l WHERE {where_sql}
                   AND strftime('%Y-%m', l.data_competencia)=?""",
                params + [mes_ym]
            ).fetchone()
            
            rec  = _centavos_to_reais(row["rec"], 0.0)
            desp = _centavos_to_reais(row["desp"], 0.0)
            
            # Conta apenas os meses que tiveram movimentação para uma média mais realista
            if rec > 0 or desp > 0:
                meses_ativos += 1
                
            meses_data.append({
                "mes": mes_ym,
                "mes_nome": ["Jan","Fev","Mar","Abr","Mai","Jun","Jul","Ago","Set","Out","Nov","Dez"][m-1],
                "receitas": rec,
                "despesas": desp,
                "saldo": rec - desp,
            })

        top_cats = conn.execute(
            f"""SELECT c.nome AS cat, ABS(SUM(l.valor)) AS total
               FROM lancamentos l
               LEFT JOIN categorias c ON c.id = l.id_categoria
               WHERE {where_sql}
               AND strftime('%Y', l.data_competencia)=?
               AND l.valor < 0
               GROUP BY l.id_categoria ORDER BY total DESC LIMIT 8""",
            params + [str(ano)]
        ).fetchall()

        # Totais e KPI Anual de Sobrevivência (Savings Rate)
        total_rec  = sum(m["receitas"] for m in meses_data)
        total_desp = sum(m["despesas"] for m in meses_data)
        saldo_anual = total_rec - total_desp
        
        # Melhoria: Média baseada em meses ativos em vez de 12 meses cegos
        divisor_media = max(1, meses_ativos if ano == datetime.now().year else 12)
        media_rec  = total_rec / divisor_media
        media_desp = total_desp / divisor_media
        
        # 🚀 NOVIDADE: Taxa de Poupança Anual
        taxa_poupanca_anual = (saldo_anual / total_rec * 100.0) if total_rec > 0 else 0.0

        anos_disponiveis = [r["ano"] for r in conn.execute(
            f"""SELECT DISTINCT strftime('%Y', l.data_competencia) AS ano
               FROM lancamentos l WHERE {where_sql} ORDER BY ano DESC""",
            params
        ).fetchall()]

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
                except Exception:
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
                    c.drawRightString(w-18*mm, y, brl(abs(float(r.get("total") or 0)) / 100))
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
        top_cats=[dict(r) for r in top_cats],
        total_rec=total_rec,
        total_desp=total_desp,
        media_rec=media_rec,
        media_desp=media_desp,
        saldo_anual=saldo_anual,
        taxa_poupanca_anual=taxa_poupanca_anual,
        anos_disponiveis=anos_disponiveis,
        app_version=APP_VERSION,
    )