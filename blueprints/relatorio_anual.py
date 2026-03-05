from __future__ import annotations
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
        where_sql, params, _, _ = _visao_where(conn, uid)
        # Dados mensais do ano
        meses_data = []
        for m in range(1, 13):
            mes_ym = f"{ano}-{m:02d}"
            row = conn.execute(
                f"""SELECT
                    COALESCE(SUM(CASE WHEN valor > 0 THEN valor ELSE 0 END),0) AS rec,
                    COALESCE(SUM(CASE WHEN valor < 0 THEN ABS(valor) ELSE 0 END),0) AS desp
                   FROM lancamentos WHERE {where_sql}
                   AND strftime('%Y-%m', data_competencia)=?""",
                params + [mes_ym]
            ).fetchone()
            rec  = _centavos_to_reais(row["rec"], 0.0)
            desp = _centavos_to_reais(row["desp"], 0.0)
            meses_data.append({
                "mes": mes_ym,
                "mes_nome": ["Jan","Fev","Mar","Abr","Mai","Jun","Jul","Ago","Set","Out","Nov","Dez"][m-1],
                "receitas": rec,
                "despesas": desp,
                "saldo": rec - desp,
            })

        # Top categorias do ano
        top_cats = conn.execute(
            f"""SELECT c.nome AS cat, ABS(SUM(l.valor)) AS total
               FROM lancamentos l
               LEFT JOIN categorias c ON c.id = l.id_categoria
               WHERE {where_sql.replace('l.','l.').replace('usuario_id','l.usuario_id') if 'l.' in where_sql else 'l.' + where_sql}
               AND strftime('%Y', l.data_competencia)=?
               AND l.valor < 0
               GROUP BY l.id_categoria ORDER BY total DESC LIMIT 8""",
            params + [str(ano)]
        ).fetchall()

        # Totais anuais
        total_rec  = sum(m["receitas"] for m in meses_data)
        total_desp = sum(m["despesas"] for m in meses_data)
        media_rec  = total_rec / 12
        media_desp = total_desp / 12

        anos_disponiveis = [r["ano"] for r in conn.execute(
            f"""SELECT DISTINCT strftime('%Y', data_competencia) AS ano
               FROM lancamentos WHERE {where_sql} ORDER BY ano DESC""",
            params
        ).fetchall()]

    return render_template(
        "relatorio_anual.html",
        ano=ano,
        meses_data=meses_data,
        top_cats=[dict(r) for r in top_cats],
        total_rec=total_rec,
        total_desp=total_desp,
        media_rec=media_rec,
        media_desp=media_desp,
        saldo_anual=total_rec - total_desp,
        anos_disponiveis=anos_disponiveis,
        app_version=APP_VERSION,
    )
