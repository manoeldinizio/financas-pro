from __future__ import annotations

import json
import logging
from datetime import datetime, date, timedelta

from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required

from database import get_db_connection, _ensure_user_config
from settings import APP_VERSION
from common import (
    _visao_where,
    gerar_recorrentes_do_mes,
    _fetch_categorias_com_subs,
    _fetch_orcamentos_map,
    _fetch_realizado_map,
    _orcamento_total_por_categoria,
    _balance_conta_ate,
)
from services import _safe_ymd, _ym_from_date, _add_months
from config import (
    _ensure_implantacao_schema,
    _resetar_execucoes_recorrente_mes,
    _garantir_lancamento_contrato_mes,
    _remover_lancamento_contrato_mes,
    _enrich_financiamento as _cfg_enrich_financiamento,
    _enrich_consorcio as _cfg_enrich_consorcio,
)
from services import _centavos_to_reais
from services import _score_saude_financeira, _detectar_recorrentes_suspeitos, calcular_fluxo_caixa_90dias
from services_v21_additions import burn_rate_info, detectar_anomalias_recorrentes
from services import (
    detectar_assinaturas_ativas, detectar_cobranças_duplicadas,
    prever_fechamento_mes, salvar_score_historico, get_score_historico,
)

bp = Blueprint("dashboard", __name__)
_log = logging.getLogger(__name__)


def _6_meses_anteriores(mes_atual_ym: str):
    """Retorna lista de 6 meses no formato 'YYYY-MM', do mais antigo ao mais recente."""
    meses = []
    for i in range(5, -1, -1):
        meses.append(_add_months(mes_atual_ym + "-01", -i)[:7])
    return meses





def _table_cols_dashboard(conn, table: str) -> set[str]:
    try:
        return {str(r['name']) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except Exception:
        return set()

def _montar_onboarding(conn, uid: int, mes_ref: str) -> dict:
    contas = int((conn.execute("SELECT COUNT(*) AS c FROM contas WHERE usuario_id = ?", (uid,)).fetchone() or {'c': 0})['c'] or 0)
    cartoes = int((conn.execute("SELECT COUNT(*) AS c FROM cartoes WHERE usuario_id = ?", (uid,)).fetchone() or {'c': 0})['c'] or 0)
    entradas = int((conn.execute("SELECT COUNT(*) AS c FROM lancamentos WHERE usuario_id = ? AND valor > 0", (uid,)).fetchone() or {'c': 0})['c'] or 0)
    recorrencias = int((conn.execute("SELECT COUNT(*) AS c FROM recorrentes WHERE usuario_id = ? AND ativo = 1", (uid,)).fetchone() or {'c': 0})['c'] or 0)
    planejamento = int((conn.execute("SELECT COUNT(*) AS c FROM orcamentos WHERE usuario_id = ? AND ano_mes = ? AND COALESCE(valor,0) > 0", (uid, mes_ref)).fetchone() or {'c': 0})['c'] or 0)
    impl = None
    try:
        impl = conn.execute("SELECT data_base, etapa_contas_concluida, etapa_cartoes_concluida, etapa_recorrencias_concluida FROM implantacao_inicial WHERE usuario_id = ?", (uid,)).fetchone()
    except Exception as e:
        _log.warning("[dashboard] onboarding implantação: %s", e)
        impl = None
    implantacao_data_base = bool(impl and impl['data_base'])
    implantacao_contas = bool(impl and int(impl['etapa_contas_concluida'] or 0) == 1)
    implantacao_cartoes = bool(impl and int(impl['etapa_cartoes_concluida'] or 0) == 1)
    implantacao_recorrencias = bool(impl and int(impl['etapa_recorrencias_concluida'] or 0) == 1)

    passos = [
        {
            'titulo': 'Definir data-base',
            'descricao': 'Fotografe sua posição atual para começar sem distorcer receitas, despesas e faturas.',
            'done': implantacao_data_base,
            'url': url_for('config.implantacao_inicial'),
            'cta': 'Abrir implantação',
        },
        {
            'titulo': 'Sincronizar saldos atuais',
            'descricao': 'Traga o saldo real das contas na data-base antes de avançar para cartões e compromissos.',
            'done': implantacao_contas,
            'url': url_for('config.implantacao_inicial'),
            'cta': 'Sincronizar contas',
        },
        {
            'titulo': 'Criar conta principal',
            'descricao': 'Cadastre a conta que concentra seu saldo do dia a dia.',
            'done': contas > 0,
            'url': url_for('contas.conta_cartao'),
            'cta': 'Abrir contas',
        },
        {
            'titulo': 'Cadastrar cartões',
            'descricao': 'Traga cartões já em uso, limite utilizado e faturas em aberto sem distorcer compras antigas.',
            'done': implantacao_cartoes or cartoes > 0,
            'url': url_for('config.implantacao_inicial'),
            'cta': 'Implantar cartões',
        },
        {
            'titulo': 'Registrar renda',
            'descricao': 'Lance pelo menos uma entrada para o sistema projetar seu mês.',
            'done': entradas > 0,
            'url': url_for('lancamentos.lancar'),
            'cta': 'Novo lançamento',
        },
        {
            'titulo': 'Definir recorrências',
            'descricao': 'Cadastre assinaturas, parcelas e débitos automáticos para automatizar alertas.',
            'done': implantacao_recorrencias or recorrencias > 0,
            'url': url_for('config.implantacao_inicial'),
            'cta': 'Implantar recorrências',
        },
        {
            'titulo': 'Montar planejamento',
            'descricao': 'Defina tetos por categoria para ativar os alertas de orçamento.',
            'done': planejamento > 0,
            'url': url_for('orcamento.orcamento', mes=mes_ref),
            'cta': 'Abrir planejamento',
        },
    ]
    concluido = sum(1 for p in passos if p['done'])
    total = len(passos)
    return {
        'passos': passos,
        'concluido': concluido,
        'total': total,
        'pct': int(round((concluido / total) * 100)) if total else 100,
        'show': concluido < total,
    }


@bp.route("/", methods=["GET"])
@bp.route("/dashboard", methods=["GET"])
@login_required
def dashboard():
    uid = int(current_user.id)
    ano = request.args.get("ano", datetime.now().strftime("%Y"))
    ano_int = int(ano)
    mes_atual = request.args.get("mes") or datetime.now().strftime("%Y-%m")

    with get_db_connection() as conn:
        try:
            criados = gerar_recorrentes_do_mes(conn, uid, mes_atual)
            if criados:
                conn.commit()
                flash(f"{criados} assinaturas automáticas geradas para {mes_atual}.", "info")
        except Exception as e:
            conn.rollback()
            import logging
            logging.getLogger(__name__).error(f"Erro ao gerar recorrentes: {e}")

        contas_rows = conn.execute("SELECT * FROM contas WHERE usuario_id = ?", (uid,)).fetchall()
        contas = [dict(c) for c in contas_rows]
        for c in contas:
            c["saldo_inicial"] = _centavos_to_reais(c.get("saldo_inicial"), 0.0)
            c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)

        # KPI extra (estilo "Tudo em uma tela")
        disponivel_total = round(sum(float(c.get("saldo_atual") or 0.0) for c in contas), 2)

        date_expr = "COALESCE(data_pagamento, data_competencia)"
        # FIX PERF-004: _visao_where faz query SQL interna; calculado UMA VEZ e reutilizado
        where_visao, params_visao, modo_casa, casa_id = _visao_where(conn, uid)
        # Variante com alias "l" derivada sem nova query SQL
        p_l = "l."
        if modo_casa and casa_id:
            where_visao_l = f"(l.usuario_id = ? OR (l.compartilhada = 1 AND l.casa_id = ?))"
            params_visao_l = [uid, casa_id]
        else:
            where_visao_l = "l.usuario_id = ?"
            params_visao_l = [uid]

        receitas_mes = _centavos_to_reais(conn.execute(
            f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos WHERE {where_visao} AND strftime('%Y-%m', {date_expr}) = ? AND valor > 0",
            (*params_visao, mes_atual)
        ).fetchone()["total"], 0.0)

        despesas_mes = abs(_centavos_to_reais(conn.execute(
            f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos WHERE {where_visao} AND strftime('%Y-%m', {date_expr}) = ? AND valor < 0",
            (*params_visao, mes_atual)
        ).fetchone()["total"], 0.0))

        saldo_mes = receitas_mes - despesas_mes

        # === NOVOS KPIs v1.5 ===
        # Taxa de poupança
        taxa_poupanca = (saldo_mes / receitas_mes * 100.0) if receitas_mes > 0 else 0.0

        # Custo de vida médio (últimas 3 meses reais)
        hoje = date.today()
        m1 = (hoje.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        m2 = _add_months(m1 + "-01", -1)[:7]
        m3 = _add_months(m1 + "-01", -2)[:7]
        rows_custo = conn.execute(
            f"SELECT strftime('%Y-%m', {date_expr}) AS ym, COALESCE(SUM(valor),0) AS total "
            f"FROM lancamentos WHERE {where_visao} AND valor < 0 AND COALESCE(realizado,'SIM') = 'SIM' "
            f"AND strftime('%Y-%m', {date_expr}) IN (?, ?, ?) GROUP BY ym",
            (*params_visao, m1, m2, m3)
        ).fetchall()
        custo_medio_3m = (
            sum(abs(_centavos_to_reais(r["total"], 0.0)) for r in rows_custo) / max(len(rows_custo), 1)
        ) if rows_custo else 0.0

        # Saldo projetado para fim do mês (saldo atual contas + receitas confirmadas - despesas confirmadas + recorrentes pendentes)
        saldo_total_contas = sum(c["saldo_atual"] for c in contas)
        recorrentes_pend = conn.execute(
            "SELECT COALESCE(SUM(r.valor), 0) AS total FROM recorrentes r "
            "WHERE r.usuario_id = ? AND COALESCE(r.ativo, 1) = 1 "
            "AND NOT EXISTS (SELECT 1 FROM recorrentes_execucoes e WHERE e.recorrente_id = r.id AND e.ano_mes = ? AND e.usuario_id = ?)",
            (uid, mes_atual, uid)
        ).fetchone()["total"]
        recorrentes_pend_r = _centavos_to_reais(recorrentes_pend, 0.0)
        saldo_projetado = saldo_total_contas + recorrentes_pend_r

        # Pendentes
        pendentes = [dict(r) for r in conn.execute(
            f"SELECT l.*, c.nome as cat_nome FROM lancamentos l LEFT JOIN categorias c ON l.id_categoria = c.id "
            f"WHERE {where_visao_l} AND COALESCE(l.realizado,'SIM') = 'NAO' ORDER BY l.vencimento ASC LIMIT 8",
            params_visao_l
        ).fetchall()]
        for p in pendentes:
            p["valor"] = _centavos_to_reais(p.get("valor"), 0.0)

        projetos = [dict(r) for r in conn.execute(
            "SELECT * FROM patrimonio WHERE usuario_id = ? AND tipo = 'projeto' ORDER BY id DESC", (uid,)
        ).fetchall()]
        for pr in projetos:
            pr["valor"] = _centavos_to_reais(pr.get("valor"), 0.0)
            pr["acumulado"] = _centavos_to_reais(pr.get("acumulado"), 0.0)

        patrimonio_raw = [dict(r) for r in conn.execute(
            "SELECT * FROM patrimonio WHERE usuario_id = ? AND tipo <> 'projeto' ORDER BY id DESC", (uid,)
        ).fetchall()]
        for pr in patrimonio_raw:
            pr["valor"] = _centavos_to_reais(pr.get("valor"), 0.0)
            pr["acumulado"] = _centavos_to_reais(pr.get("acumulado"), 0.0)
            pr["saldo_devedor"] = _centavos_to_reais(pr.get("saldo_devedor"), 0.0)
        patrimonio_total = sum(float(p.get("valor") or 0.0) for p in patrimonio_raw)

        # Gráfico anual (receitas/despesas por mês)
        rec_ano = conn.execute(
            f"SELECT strftime('%m', {date_expr}) AS mm, SUM(valor) AS total FROM lancamentos WHERE {where_visao} AND strftime('%Y', {date_expr}) = ? AND valor > 0 GROUP BY mm",
            (*params_visao, str(ano_int))
        ).fetchall()
        desp_ano = conn.execute(
            f"SELECT strftime('%m', {date_expr}) AS mm, SUM(valor) AS total FROM lancamentos WHERE {where_visao} AND strftime('%Y', {date_expr}) = ? AND valor < 0 GROUP BY mm",
            (*params_visao, str(ano_int))
        ).fetchall()

        rec_map = {int(r["mm"]): _centavos_to_reais(r["total"], 0.0) for r in rec_ano}
        desp_map = {int(r["mm"]): abs(_centavos_to_reais(r["total"], 0.0)) for r in desp_ano}
        receitas_meses = [rec_map.get(m, 0.0) for m in range(1, 13)]
        despesas_meses = [desp_map.get(m, 0.0) for m in range(1, 13)]

        # === NOVO: Gráfico Donut - Despesas por categoria do mês atual ===
        donut_rows = conn.execute(
            f"SELECT c.nome AS cat, COALESCE(SUM(l.valor), 0) AS total "
            f"FROM lancamentos l LEFT JOIN categorias c ON l.id_categoria = c.id "
            f"WHERE {where_visao_l} AND strftime('%Y-%m', COALESCE(l.data_pagamento, l.data_competencia)) = ? AND l.valor < 0 "
            f"GROUP BY l.id_categoria ORDER BY total ASC",
            (*params_visao_l, mes_atual)
        ).fetchall()
        donut_labels = [r["cat"] or "Sem categoria" for r in donut_rows]
        donut_values = [round(abs(_centavos_to_reais(r["total"], 0.0)), 2) for r in donut_rows]

        # === NOVO: Tendência 6 meses ===
        seis_meses = _6_meses_anteriores(mes_atual)
        trend_rec = []
        trend_desp = []
        for ym in seis_meses:
            r_v = conn.execute(
                f"SELECT COALESCE(SUM(valor),0) AS t FROM lancamentos WHERE {where_visao} AND strftime('%Y-%m', {date_expr}) = ? AND valor > 0",
                (*params_visao, ym)
            ).fetchone()["t"]
            d_v = conn.execute(
                f"SELECT COALESCE(SUM(valor),0) AS t FROM lancamentos WHERE {where_visao} AND strftime('%Y-%m', {date_expr}) = ? AND valor < 0",
                (*params_visao, ym)
            ).fetchone()["t"]
            trend_rec.append(round(_centavos_to_reais(r_v, 0.0), 2))
            trend_desp.append(round(abs(_centavos_to_reais(d_v, 0.0)), 2))

        # === NOVO: Evolução patrimônio líquido (últimos 12 snapshots) ===
        snaps = conn.execute(
            "SELECT ano_mes, patrimonio_liquido FROM patrimonio_snapshots WHERE usuario_id = ? ORDER BY ano_mes ASC LIMIT 12",
            (uid,)
        ).fetchall()
        patr_labels = [s["ano_mes"] for s in snaps]
        patr_values = [round(_centavos_to_reais(s["patrimonio_liquido"], 0.0), 2) for s in snaps]

        # KPI: Investido (usa o último snapshot; fallback para tabela patrimônio)
        investido_total = 0.0
        try:
            last_snap = conn.execute(
                "SELECT total_fixa, total_variavel FROM patrimonio_snapshots WHERE usuario_id = ? ORDER BY ano_mes DESC LIMIT 1",
                (uid,)
            ).fetchone()
            if last_snap:
                investido_cent = int(last_snap["total_fixa"] or 0) + int(last_snap["total_variavel"] or 0)
                investido_total = round(_centavos_to_reais(investido_cent, 0.0), 2)
            else:
                row_inv = conn.execute(
                    "SELECT COALESCE(SUM(valor),0) AS total FROM patrimonio WHERE usuario_id = ? AND classe_investimento IN ('Fixa', 'Variável')",
                    (uid,)
                ).fetchone()
                investido_total = round(_centavos_to_reais(row_inv["total"], 0.0), 2)
        except Exception as _e:
            _log.warning("[dashboard] investido_total fallback: %s", _e)
            investido_total = 0.0

        try:
            cfg = _ensure_user_config(conn, uid)
            alertas = []

            incluir_pendentes = bool(cfg.get("incluir_pendentes_orcamento", 1))
            categorias = _fetch_categorias_com_subs(conn, uid)
            orc_map = _fetch_orcamentos_map(conn, uid, mes_atual)
            real_map = _fetch_realizado_map(conn, uid, mes_atual, incluir_pendentes, casa_id if modo_casa else None)
            orc_cat_total = _orcamento_total_por_categoria(categorias, orc_map)

            total_orc_desp = 0.0
            total_real_desp = 0.0
            for c in categorias:
                if c["tipo"] == "Despesa":
                    cid = int(c["id"])
                    total_orc_desp += float(orc_cat_total.get(cid, 0.0))
                    total_real_desp += float(real_map.get((cid, None), 0.0)) + sum(
                        float(real_map.get((cid, int(s["id"])), 0.0)) for s in c.get("subs", [])
                    )

            orc_pct = (total_real_desp / total_orc_desp * 100.0) if total_orc_desp > 0 else 0.0

            meses_reserva = int(cfg.get("reserva_meses", 6))
            last3 = [m1, m2, m3]
            rows2 = conn.execute(
                f"SELECT strftime('%Y-%m', data_competencia) AS ym, COALESCE(SUM(valor),0) AS total "
                f"FROM lancamentos WHERE usuario_id = ? AND valor < 0 AND COALESCE(realizado,'SIM') = 'SIM' "
                f"AND strftime('%Y-%m', data_competencia) IN (?, ?, ?) GROUP BY ym",
                (uid, last3[0], last3[1], last3[2])
            ).fetchall()
            media_desp = sum(abs(_centavos_to_reais(r["total"], 0.0)) for r in rows2) / 3.0 if rows2 else 0.0
            reserva_alvo = media_desp * meses_reserva
            reserva_atual = _centavos_to_reais(conn.execute(
                "SELECT COALESCE(SUM(COALESCE(acumulado,0)),0) AS total FROM patrimonio "
                "WHERE usuario_id = ? AND (lower(tipo) IN ('reserva','projeto') OR lower(descricao) LIKE '%reserva%')",
                (uid,)
            ).fetchone()["total"], 0.0)
            reserva_pct = (reserva_atual / reserva_alvo * 100.0) if reserva_alvo > 0 else 0.0

            dias_alerta = int(cfg.get("alerta_vencimentos_dias", 7))
            hoje_ymd = date.today().strftime("%Y-%m-%d")
            limite_ymd = (date.today() + timedelta(days=dias_alerta)).strftime("%Y-%m-%d")

            row_cnt = conn.execute(
                f"SELECT COUNT(*) AS c FROM lancamentos l WHERE {where_visao_l} AND COALESCE(l.realizado,'SIM') = 'NAO' "
                f"AND COALESCE(l.meio_pagamento,'') NOT LIKE 'cartao_%' "
                f"AND date(COALESCE(l.vencimento, l.data_competencia)) BETWEEN date(?) AND date(?)",
                (*params_visao_l, hoje_ymd, limite_ymd)
            ).fetchone()
            if int(row_cnt["c"] or 0) > 0:
                alertas.append({"tipo": "warning", "msg": f"Você tem {int(row_cnt['c'])} pendente(s) vencendo nos próximos {dias_alerta} dia(s).", "url": url_for('lancamentos.lancamentos', pendentes_vencidos=1), "acao": "Ver no extrato"})

            pct_lim = float(cfg.get("alerta_orcamento_pct", 90))
            if total_orc_desp > 0 and orc_pct >= pct_lim:
                alertas.append({"tipo": "danger", "msg": f"Planejamento consumido em {orc_pct:.0f}% (alerta configurado para ≥ {pct_lim:.0f}%).", "url": url_for('orcamento.orcamento', mes=mes_atual), "acao": "Ajustar planejamento"})

            pct_lim_cart = float(cfg.get("alerta_limite_cartao_pct", 85))
            for c in conn.execute("SELECT id, nome, limite FROM cartoes WHERE usuario_id = ?", (uid,)).fetchall():
                limite = _centavos_to_reais(c["limite"], 0.0)
                if limite > 0:
                    usado = abs(_centavos_to_reais(conn.execute(
                        "SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ? "
                        "AND COALESCE(ano_mes_fatura, strftime('%Y-%m', data_competencia)) = ? AND valor < 0",
                        (uid, f"cartao_{c['id']}", mes_atual)
                    ).fetchone()["total"], 0.0))
                    pct_cart = (usado / limite * 100.0)
                    if pct_cart >= pct_lim_cart:
                        alertas.append({"tipo": "warning", "msg": f"Cartão {c['nome']}: {pct_cart:.0f}% do limite consumido na fatura {mes_atual}.", "url": url_for('contas.conta_cartao'), "acao": "Ver cartões"})

            row_overdue = conn.execute(
                f"SELECT COUNT(*) AS c FROM lancamentos l WHERE {where_visao_l} AND COALESCE(l.realizado,'SIM')='NAO' "
                f"AND COALESCE(l.meio_pagamento,'') NOT LIKE 'cartao_%' "
                f"AND date(COALESCE(l.vencimento, l.data_competencia)) < date(?)",
                (*params_visao_l, hoje_ymd),
            ).fetchone()
            qtd_overdue = int(row_overdue['c'] or 0)
            if qtd_overdue > 0:
                alertas.append({
                    "tipo": "danger",
                    "msg": f"Você tem {qtd_overdue} obrigação(ões) direta(s) já vencida(s).",
                    "url": url_for('dashboard.auditoria', mes=mes_atual),
                    "acao": "Abrir auditoria",
                })

            if float(saldo_projetado or 0) < 0:
                alertas.append({
                    "tipo": "danger",
                    "msg": f"A projeção de caixa indica saldo negativo de R$ {abs(float(saldo_projetado)):,.2f} até o fim do período.".replace(',', 'X').replace('.', ',').replace('X', '.'),
                    "url": url_for('orcamento.orcamento', mes=mes_atual),
                    "acao": "Rever planejamento",
                })

            row_rec = conn.execute(
                """
                SELECT COUNT(*) AS c
                  FROM recorrentes r
             LEFT JOIN contas co ON r.meio_pagamento = ('conta_' || co.id) AND co.usuario_id = ?
             LEFT JOIN cartoes ca ON r.meio_pagamento = ('cartao_' || ca.id) AND ca.usuario_id = ?
                 WHERE r.usuario_id = ? AND r.ativo = 1
                   AND ((r.meio_pagamento LIKE 'conta_%' AND co.id IS NULL)
                    OR  (r.meio_pagamento LIKE 'cartao_%' AND ca.id IS NULL))
                """,
                (uid, uid, uid),
            ).fetchone()
            qtd_rec_invalidas = int(row_rec['c'] or 0)
            if qtd_rec_invalidas > 0:
                alertas.append({
                    "tipo": "warning",
                    "msg": f"Há {qtd_rec_invalidas} recorrência(s) com conta ou cartão ausente.",
                    "url": url_for('patrimonio.recorrentes'),
                    "acao": "Revisar recorrências",
                })

            onboarding = _montar_onboarding(conn, uid, mes_atual)

        except Exception as e:
            import logging
            logging.getLogger(__name__).error(f"Erro KPIs dashboard: {e}")
            cfg, total_orc_desp, total_real_desp, orc_pct = {}, 0.0, 0.0, 0.0
            reserva_alvo, reserva_atual, reserva_pct, alertas = 0.0, 0.0, 0.0, []
            onboarding = {'passos': [], 'concluido': 0, 'total': 0, 'pct': 0, 'show': False}

        # === HEURÍSTICA: Score de saúde financeira ===
        try:
            metas_ativas = len(projetos)
            saude = _score_saude_financeira(
                receitas_mes, despesas_mes,
                reserva_atual, reserva_alvo,
                metas_ativas
            )
        except Exception as _e:
            _log.warning('[dashboard] _score_saude uid=%s: %s', uid, _e)
            saude = {'score': 0, 'nivel': 'Sem dados', 'cor': '#8b949e', 'dicas': []}

        # v26: Persistir score no histórico
        try:
            # FIX BUG-01: Usar as variáveis reais do mês convertidas para centavos.
            salvar_score_historico(
                conn, uid, mes_atual,
                saude.get('score', 0), saude.get('nivel', ''),
                int(receitas_mes * 100),
                int(despesas_mes * 100),
            )
        except Exception as _e:
            import logging as _lg
            _lg.getLogger(__name__).warning("[dashboard] salvar_score_historico uid=%s mes=%s: %s", uid, mes_atual, _e)

        # === HEURÍSTICA: Detectar recorrentes suspeitos ===
        try:
            recorrentes_suspeitos = _detectar_recorrentes_suspeitos(conn, uid, meses=3)
            # Mostrar só os 3 primeiros no dashboard
            recorrentes_suspeitos = recorrentes_suspeitos[:3]
            for rs in recorrentes_suspeitos:
                rs['valor_reais'] = _centavos_to_reais(abs(rs['valor_centavos']), 0.0)
        except Exception as _e:
            _log.warning('[dashboard] _detectar_recorrentes uid=%s: %s', uid, _e)
            recorrentes_suspeitos = []

        # ── NOVO v21: Anomalias em Recorrentes ──────────────────────────────
        try:
            anomalias_rec = detectar_anomalias_recorrentes(conn, uid)
        except Exception as _e:
            _log.warning('[dashboard] detectar_anomalias uid=%s: %s', uid, _e)
            anomalias_rec = []

        # v26: Assinaturas detectadas
        try:
            assinaturas = detectar_assinaturas_ativas(conn, uid)
        except Exception as _e:
            _log.warning('[dashboard] detectar_assinaturas uid=%s: %s', uid, _e)
            assinaturas = []

        # v26: Cobranças duplicadas
        try:
            duplicadas = detectar_cobranças_duplicadas(conn, uid)
        except Exception as _e:
            _log.warning('[dashboard] detectar_duplicadas uid=%s: %s', uid, _e)
            duplicadas = []

        # v26: Previsão de fechamento do mês
        try:
            previsao_mes = prever_fechamento_mes(conn, uid, mes_atual)
        except Exception as _e:
            _log.warning('[dashboard] prever_fechamento uid=%s: %s', uid, _e)
            previsao_mes = {}

        # v26: Score histórico
        try:
            score_hist = get_score_historico(conn, uid, 12)
        except Exception as _e:
            _log.warning('[dashboard] get_score_hist uid=%s: %s', uid, _e)
            score_hist = []

        # ── NOVO v21: Termômetro de Burn Rate ───────────────────────────────
        try:
            burn_rate = burn_rate_info(
                conn, uid, mes_atual,
                casa_id if casa_id else None
            )
        except Exception as _e:
            _log.warning("[dashboard] burn_rate uid=%s: %s", uid, _e)
            burn_rate = {"categorias": [], "dia_atual": 1, "dias_no_mes": 30, "dias_restantes": 15}

        # NOVO-FLUXO-001 (v50): Gráfico de saldo projetado 30 dias (4 primeiras semanas)
        try:
            fluxo_raw = calcular_fluxo_caixa_90dias(conn, uid)
            fluxo_30dias = json.dumps([
                {
                    "label": f"Sem. {s['semana']} ({s['inicio'][5:10]})",
                    "saldo": round(s["saldo_projetado"], 2),
                    "entradas": round(s["entradas"], 2),
                    "saidas": round(s["saidas"], 2),
                }
                for s in fluxo_raw[:4]
            ])
        except Exception as _e:
            _log.warning("[dashboard] fluxo_30dias uid=%s: %s", uid, _e)
            fluxo_30dias = json.dumps([])

        return render_template(
            "dashboard.html",
            contas=contas,
            receitas_mes=receitas_mes,
            despesas_mes=despesas_mes,
            saldo_mes=saldo_mes,
            taxa_poupanca=taxa_poupanca,
            custo_medio_3m=custo_medio_3m,
            saldo_projetado=saldo_projetado,
            pendentes=pendentes,
            alertas=alertas,
            patrimonio=patrimonio_raw,
            patrimonio_total=patrimonio_total,
            projetos=projetos,
            receitas_meses=receitas_meses,
            despesas_meses=despesas_meses,
            ano=ano_int,
            orc_total_despesas=total_orc_desp,
            orc_real_despesas=total_real_desp,
            orc_pct=orc_pct,
            reserva_alvo=reserva_alvo,
            reserva_atual=reserva_atual,
            reserva_pct=reserva_pct,
            app_version=APP_VERSION,
            mes=mes_atual,
            donut_labels=donut_labels,
            donut_values=donut_values,
            trend_labels=seis_meses,
            trend_rec=trend_rec,
            trend_desp=trend_desp,
            patr_labels=json.dumps(patr_labels),
            patr_values=json.dumps(patr_values),
            saude=saude,
            recorrentes_suspeitos=recorrentes_suspeitos,
            anomalias_rec=anomalias_rec,
            assinaturas=assinaturas,
            duplicadas=duplicadas,
            previsao_mes=previsao_mes,
            score_hist=score_hist,
            burn_rate=burn_rate,
            disponivel_total=disponivel_total,
            investido_total=investido_total,
            fluxo_30dias=fluxo_30dias,
            onboarding=onboarding,
        )


# =============================================================================
# AUDITORIA
# =============================================================================

@bp.route('/auditoria', methods=['GET'])
@login_required
def auditoria():
    uid = int(current_user.id)
    mes = (request.args.get('mes') or datetime.now().strftime('%Y-%m')).strip()

    with get_db_connection() as conn:
        where_visao, params_visao, modo_casa_eff, casa_id = _visao_where(conn, uid)
        sem_cat = [dict(r) for r in conn.execute(
            f"SELECT id, data_competencia, vencimento, descricao, cliente_fornecedor, valor, meio_pagamento, realizado "
            f"FROM lancamentos WHERE {where_visao} AND id_categoria IS NULL AND date(data_competencia) >= date('now','-60 day') "
            f"ORDER BY date(data_competencia) DESC LIMIT 200",
            params_visao
        ).fetchall()]

        contas_map = {f"conta_{c['id']}": c["nome"] for c in conn.execute("SELECT id, nome FROM contas WHERE usuario_id = ?", (uid,)).fetchall()}
        cartoes_map = {f"cartao_{c['id']}": c["nome"] for c in conn.execute("SELECT id, nome FROM cartoes WHERE usuario_id = ?", (uid,)).fetchall()}

        for r in sem_cat:
            r["valor"] = _centavos_to_reais(r.get("valor"), 0.0)
            mp = str(r.get("meio_pagamento") or "")
            if mp.startswith("conta_"):
                r["meio_nome"] = contas_map.get(mp) or "Conta"
            elif mp.startswith("cartao_"):
                r["meio_nome"] = cartoes_map.get(mp) or "Cartão"
            else:
                r["meio_nome"] = mp

        vencidos = [dict(r) for r in conn.execute(
            f"SELECT id, data_competencia, vencimento, descricao, cliente_fornecedor, valor, meio_pagamento "
            f"FROM lancamentos WHERE {where_visao} AND COALESCE(realizado,'SIM') = 'NAO' "
            f"AND COALESCE(meio_pagamento,'') NOT LIKE 'cartao_%' "
            f"AND COALESCE(valor,0) < 0 "
            f"AND date(COALESCE(vencimento,data_competencia)) < date('now') "
            f"ORDER BY date(COALESCE(vencimento,data_competencia)) DESC LIMIT 200",
            params_visao
        ).fetchall()]
        for r in vencidos:
            r["valor"] = _centavos_to_reais(r.get("valor"), 0.0)
            mp = str(r.get("meio_pagamento") or "")
            if mp.startswith("conta_"):
                r["meio_nome"] = contas_map.get(mp) or "Conta"
            elif mp.startswith("cartao_"):
                r["meio_nome"] = cartoes_map.get(mp) or "Cartão"
            else:
                r["meio_nome"] = mp

        duplicados = conn.execute(
            "SELECT fingerprint, COUNT(*) AS qtd FROM lancamentos WHERE usuario_id = ? AND fingerprint IS NOT NULL AND fingerprint <> '' "
            "GROUP BY fingerprint HAVING COUNT(*) > 1 ORDER BY qtd DESC LIMIT 50",
            (uid,)
        ).fetchall()

        check_cartoes = []
        mes_chk = mes if len(mes) == 7 else datetime.now().strftime('%Y-%m')
        cartoes = conn.execute("SELECT id, nome FROM cartoes WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()
        for c in cartoes:
            cid = int(c["id"])
            meio = f"cartao_{cid}"
            ciclo_expr = "COALESCE(ano_mes_ciclo, ano_mes_fatura, strftime('%Y-%m', data_competencia))"
            total_fatura = abs(_centavos_to_reais(conn.execute(
                f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos "
                f"WHERE usuario_id = ? AND meio_pagamento = ? AND {ciclo_expr} = ?",
                (uid, meio, mes_chk),
            ).fetchone()["total"], 0.0))
            
            # FIX BUG-02: Otimização na consulta de pagamentos da fatura
            pag_row = conn.execute(
                "SELECT COALESCE(SUM(valor),0) AS total_pago FROM pagamentos_fatura WHERE usuario_id = ? AND cartao_id = ? AND ano_mes = ?",
                (uid, cid, mes_chk)
            ).fetchone()
            pago = _centavos_to_reais(pag_row["total_pago"] if pag_row else 0, 0.0)
            
            diff = round(float(pago) - float(total_fatura), 2)
            ok = abs(diff) <= 0.01
            if total_fatura > 0 or pago > 0:
                check_cartoes.append({
                    "cartao": c["nome"], "ano_mes": mes_chk,
                    "total_fatura": float(total_fatura), "pago": float(pago),
                    "diff": float(diff), "ok": bool(ok),
                })

        check_cartoes.sort(key=lambda x: (x["ok"], x["cartao"]))

        implantacao_contas = []
        implantacao_cartoes = []
        implantacao_recorrencias_aud = []
        implantacao_contratos_aud = []
        implantacao_resumo = {'mes_base': None, 'recorrencias_alertas': 0, 'contratos_alertas': 0}
        matriz_coerencia = []
        try:
            impl_base = conn.execute("SELECT data_base FROM implantacao_inicial WHERE usuario_id=?", (uid,)).fetchone()
            implantacao_resumo['mes_base'] = str((impl_base or {}).get('data_base') if hasattr(impl_base, 'get') else (impl_base['data_base'] if impl_base and 'data_base' in impl_base.keys() else ''))[:7] or None
        except Exception:
            implantacao_resumo['mes_base'] = None
        try:
            impl_contas_cols = _table_cols_dashboard(conn, 'implantacao_contas_snapshot')
            conta_nome_expr = 's.conta_nome' if 'conta_nome' in impl_contas_cols else "('Conta #' || s.conta_id)"
            saldo_disp_expr = 'COALESCE(s.saldo_disponivel, s.saldo_inicial, 0)' if 'saldo_disponivel' in impl_contas_cols else 'COALESCE(s.saldo_inicial, 0)'
            is_principal_expr = 'COALESCE(s.is_principal,0)' if 'is_principal' in impl_contas_cols else '0'
            order_impl = []
            if 'is_principal' in impl_contas_cols:
                order_impl.append('COALESCE(s.is_principal,0) DESC')
            order_impl.append('conta')
            contas_impl = conn.execute(
                f"SELECT s.conta_id, {conta_nome_expr} AS conta, {saldo_disp_expr} AS saldo_disponivel, {is_principal_expr} AS is_principal, c.id AS conta_atual_id, COALESCE(c.saldo_atual,0) AS saldo_atual "
                f"FROM implantacao_contas_snapshot s "
                f"LEFT JOIN contas c ON c.id = s.conta_id AND c.usuario_id = s.usuario_id "
                f"WHERE s.usuario_id = ? ORDER BY {', '.join(order_impl)}",
                (uid,),
            ).fetchall()
            for row in contas_impl:
                snap_cent = int(row['saldo_disponivel'] or 0)
                atual_cent = int(row['saldo_atual'] or 0)
                implantacao_contas.append({
                    'conta': row['conta'],
                    'principal': bool(row['is_principal']),
                    'saldo_implantado': _centavos_to_reais(snap_cent, 0.0),
                    'saldo_atual': _centavos_to_reais(atual_cent, 0.0),
                    'delta': _centavos_to_reais(atual_cent - snap_cent, 0.0),
                    'ok': bool(row['conta_atual_id']),
                })
        except Exception as e:
            _log.warning('[auditoria] contas implantação: %s', e)

        try:
            impl_cartoes_cols = _table_cols_dashboard(conn, 'implantacao_cartoes_snapshot')
            cartao_nome_expr = 's.cartao_nome' if 'cartao_nome' in impl_cartoes_cols else "('Cartão #' || s.cartao_id)"
            mes_expr = 's.mes_fatura_aberta' if 'mes_fatura_aberta' in impl_cartoes_cols else "''"
            limite_expr = 'COALESCE(s.limite_utilizado,0)' if 'limite_utilizado' in impl_cartoes_cols else '0'
            fatura_expr = 'COALESCE(s.fatura_aberta,0)' if 'fatura_aberta' in impl_cartoes_cols else '0'
            cartoes_impl = conn.execute(
                f"SELECT s.cartao_id, {cartao_nome_expr} AS cartao, {mes_expr} AS mes_fatura_aberta, {limite_expr} AS limite_utilizado, {fatura_expr} AS fatura_aberta, c.id AS cartao_atual_id "
                f"FROM implantacao_cartoes_snapshot s "
                f"LEFT JOIN cartoes c ON c.id = s.cartao_id AND c.usuario_id = s.usuario_id "
                f"WHERE s.usuario_id = ? ORDER BY cartao",
                (uid,),
            ).fetchall()
            for row in cartoes_impl:
                cartao_id = int(row['cartao_id'])
                mes_impl = str(row['mes_fatura_aberta'] or '')[:7]
                meio = f'cartao_{cartao_id}'
                raw_pendente = 0
                total_pago_cent = 0
                if row['cartao_atual_id'] and mes_impl:
                    raw_pendente = int(conn.execute(
                        f"SELECT COALESCE(SUM(valor),0) AS total FROM lancamentos WHERE usuario_id = ? AND meio_pagamento = ? AND COALESCE(realizado,'SIM') = 'NAO' AND COALESCE(ano_mes_ciclo, ano_mes_fatura, strftime('%Y-%m', data_competencia)) = ?",
                        (uid, meio, mes_impl),
                    ).fetchone()['total'] or 0)
                    total_pago_cent = int((conn.execute(
                        "SELECT COALESCE(SUM(valor),0) AS total FROM pagamentos_fatura WHERE usuario_id = ? AND cartao_id = ? AND ano_mes = ?",
                        (uid, cartao_id, mes_impl),
                    ).fetchone() or {'total': 0})['total'] or 0)
                fatura_impl_cent = int(row['fatura_aberta'] or 0)
                fatura_aberta_agora_cent = max(0, -raw_pendente) + fatura_impl_cent
                if not row['cartao_atual_id']:
                    status = 'Cartão removido'
                    ok = False
                elif fatura_impl_cent <= 0:
                    status = 'Sem saldo implantado'
                    ok = True
                elif total_pago_cent >= fatura_impl_cent:
                    status = 'Liquidada'
                    ok = True
                else:
                    status = 'Em aberto'
                    ok = False
                implantacao_cartoes.append({
                    'cartao': row['cartao'],
                    'ano_mes': mes_impl or mes_chk,
                    'limite_utilizado': _centavos_to_reais(int(row['limite_utilizado'] or 0), 0.0),
                    'fatura_implantada': _centavos_to_reais(fatura_impl_cent, 0.0),
                    'fatura_aberta_agora': _centavos_to_reais(fatura_aberta_agora_cent, 0.0),
                    'status': status,
                    'ok': ok,
                })
        except Exception as e:
            _log.warning('[auditoria] cartoes implantação: %s', e)

        try:
            impl_rec_cols = _table_cols_dashboard(conn, 'implantacao_recorrentes_snapshot')
            if impl_rec_cols:
                desc_expr = 'descricao' if 'descricao' in impl_rec_cols else "('Recorrência #' || recorrente_id)"
                if 'meio_label' in impl_rec_cols and 'meio_pagamento' in impl_rec_cols:
                    meio_expr = "COALESCE(meio_label, meio_pagamento, 'Dinheiro')"
                elif 'meio_label' in impl_rec_cols:
                    meio_expr = "COALESCE(meio_label, 'Dinheiro')"
                elif 'meio_pagamento' in impl_rec_cols:
                    meio_expr = "COALESCE(meio_pagamento, 'Dinheiro')"
                else:
                    meio_expr = "'Dinheiro'"
                status_expr = "LOWER(COALESCE(status_mes,'pendente'))" if 'status_mes' in impl_rec_cols else "'pendente'"
                valor_expr = 'COALESCE(valor,0)' if 'valor' in impl_rec_cols else '0'
                data_expr = 'COALESCE(data_base,'')' if 'data_base' in impl_rec_cols else "''"
                rec_rows = conn.execute(
                    f"SELECT recorrente_id, {desc_expr} AS descricao, {meio_expr} AS meio_label, {status_expr} AS status_mes, {valor_expr} AS valor, {data_expr} AS data_base FROM implantacao_recorrentes_snapshot WHERE usuario_id=? ORDER BY descricao",
                    (uid,),
                ).fetchall()
                for row in rec_rows:
                    mes_base = str(row['data_base'] or implantacao_resumo.get('mes_base') or mes_chk)[:7]
                    exec_rows = conn.execute(
                        "SELECT COALESCE(l.realizado,'SIM') AS realizado FROM recorrentes_execucoes e JOIN lancamentos l ON l.id=e.lancamento_id WHERE e.usuario_id=? AND e.recorrente_id=? AND (e.ano_mes=? OR e.ano_mes LIKE ?) ORDER BY l.id DESC",
                        (uid, int(row['recorrente_id']), mes_base, f'{mes_base}%'),
                    ).fetchall()
                    has_gen = bool(exec_rows)
                    has_paid = any(str(r['realizado'] or 'SIM').upper() == 'SIM' for r in exec_rows)
                    has_pending = any(str(r['realizado'] or 'SIM').upper() != 'SIM' for r in exec_rows)
                    esperado = str(row['status_mes'] or 'pendente').lower()
                    if esperado == 'pago':
                        reflexo = 'Gerada e paga no mês-base' if has_paid else ('Gerada e pendente no mês-base' if has_gen else 'Sem lançamento gerado no mês-base')
                        ok = has_paid
                    elif esperado == 'pausado':
                        reflexo = 'Sem lançamento gerado no mês-base' if not has_gen else ('Gerada e paga no mês-base' if has_paid else 'Gerada e pendente no mês-base')
                        ok = not has_gen
                    else:
                        reflexo = 'Gerada e pendente no mês-base' if has_pending else ('Gerada e paga no mês-base' if has_paid else 'Sem lançamento gerado no mês-base')
                        ok = has_pending
                    implantacao_recorrencias_aud.append({
                        'recorrente_id': int(row['recorrente_id'] or 0),
                        'descricao': row['descricao'],
                        'meio_label': row['meio_label'],
                        'valor': _centavos_to_reais(int(row['valor'] or 0), 0.0),
                        'mes_base': mes_base,
                        'esperado': 'Pago' if esperado == 'pago' else ('Pausado' if esperado == 'pausado' else 'Pendente'),
                        'reflexo': reflexo,
                        'ok': ok,
                    })
                implantacao_resumo['recorrencias_alertas'] = sum(1 for r in implantacao_recorrencias_aud if not r['ok'])
        except Exception as e:
            _log.warning('[auditoria] recorrencias implantação: %s', e)

        try:
            impl_fin_cols = _table_cols_dashboard(conn, 'implantacao_financiamentos_snapshot')
            if impl_fin_cols:
                fin_rows = conn.execute(
                    "SELECT financiamento_id, COALESCE(nome, 'Financiamento') AS nome, COALESCE(data_base,'') AS data_base, COALESCE(status,'EM_ANDAMENTO') AS status FROM implantacao_financiamentos_snapshot WHERE usuario_id=? ORDER BY nome",
                    (uid,),
                ).fetchall()
                for row in fin_rows:
                    mes_base = str(row['data_base'] or implantacao_resumo.get('mes_base') or mes_chk)[:7]
                    fin = conn.execute("SELECT id, nome, COALESCE(status,'EM_ANDAMENTO') AS status, ativo FROM financiamentos WHERE id=? AND usuario_id=?", (int(row['financiamento_id']), uid)).fetchone()
                    existe = bool(fin)
                    status_atual = str((fin['status'] if fin else row['status']) or 'EM_ANDAMENTO').upper()
                    ativo = bool(fin and int(fin['ativo'] or 0) == 1)
                    obrig = conn.execute(
                        "SELECT COUNT(*) AS c FROM lancamentos WHERE usuario_id=? AND (COALESCE(ano_mes_ciclo, ano_mes_fatura, strftime('%Y-%m', data_competencia))=? OR substr(COALESCE(data_competencia,''),1,7)=?) AND descricao LIKE ?",
                        (uid, mes_base, mes_base, f"%{row['nome']}%"),
                    ).fetchone()
                    tem_obrig = int((obrig or {'c': 0})['c'] or 0) > 0
                    if not existe:
                        reflexo = 'Contrato não encontrado no módulo operacional'
                        ok = False
                    elif status_atual in {'PAUSADO', 'QUITADO'} or not ativo:
                        reflexo = 'Contrato pausado/quitado sem obrigação do mês' if not tem_obrig else 'Contrato pausado/quitado com obrigação do mês'
                        ok = not tem_obrig
                    else:
                        reflexo = 'Contrato ativo com obrigação do mês refletida' if tem_obrig else 'Contrato ativo sem obrigação do mês'
                        ok = tem_obrig
                    implantacao_contratos_aud.append({
                        'tipo': 'Financiamento',
                        'contrato_id': int(row['financiamento_id'] or 0),
                        'nome': row['nome'],
                        'mes_base': mes_base,
                        'status': status_atual,
                        'reflexo': reflexo,
                        'ok': ok,
                    })
            impl_con_cols = _table_cols_dashboard(conn, 'implantacao_consorcios_snapshot')
            if impl_con_cols:
                con_rows = conn.execute(
                    "SELECT consorcio_id, COALESCE(nome, 'Consórcio') AS nome, COALESCE(data_base,'') AS data_base, COALESCE(status,'EM_ANDAMENTO') AS status FROM implantacao_consorcios_snapshot WHERE usuario_id=? ORDER BY nome",
                    (uid,),
                ).fetchall()
                for row in con_rows:
                    mes_base = str(row['data_base'] or implantacao_resumo.get('mes_base') or mes_chk)[:7]
                    con = conn.execute("SELECT id, nome, COALESCE(status,'EM_ANDAMENTO') AS status, ativo FROM consorcios WHERE id=? AND usuario_id=?", (int(row['consorcio_id']), uid)).fetchone()
                    existe = bool(con)
                    status_atual = str((con['status'] if con else row['status']) or 'EM_ANDAMENTO').upper()
                    ativo = bool(con and int(con['ativo'] or 0) == 1)
                    obrig = conn.execute(
                        "SELECT COUNT(*) AS c FROM lancamentos WHERE usuario_id=? AND (COALESCE(ano_mes_ciclo, ano_mes_fatura, strftime('%Y-%m', data_competencia))=? OR substr(COALESCE(data_competencia,''),1,7)=?) AND descricao LIKE ?",
                        (uid, mes_base, mes_base, f"%{row['nome']}%"),
                    ).fetchone()
                    tem_obrig = int((obrig or {'c': 0})['c'] or 0) > 0
                    if not existe:
                        reflexo = 'Contrato não encontrado no módulo operacional'
                        ok = False
                    elif status_atual in {'PAUSADO', 'QUITADO'} or not ativo:
                        reflexo = 'Contrato pausado/quitado sem obrigação do mês' if not tem_obrig else 'Contrato pausado/quitado com obrigação do mês'
                        ok = not tem_obrig
                    else:
                        reflexo = 'Contrato ativo com obrigação do mês refletida' if tem_obrig else 'Contrato ativo sem obrigação do mês'
                        ok = tem_obrig
                    implantacao_contratos_aud.append({
                        'tipo': 'Consórcio',
                        'contrato_id': int(row['consorcio_id'] or 0),
                        'nome': row['nome'],
                        'mes_base': mes_base,
                        'status': status_atual,
                        'reflexo': reflexo,
                        'ok': ok,
                    })
                implantacao_resumo['contratos_alertas'] = sum(1 for r in implantacao_contratos_aud if not r['ok'])
        except Exception as e:
            _log.warning('[auditoria] contratos implantação: %s', e)

        try:
            hoje = date.today().strftime('%Y-%m-%d')
            contas_div = []
            for c in conn.execute("SELECT id, nome, COALESCE(saldo_atual,0) AS saldo_atual FROM contas WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall():
                conta_id = int(c['id'])
                saldo_calc = int(_balance_conta_ate(conn, uid, conta_id, hoje, casa_id if modo_casa_eff else None) or 0)
                saldo_salvo = int(c['saldo_atual'] or 0)
                diff = saldo_salvo - saldo_calc
                if abs(diff) > 1:
                    contas_div.append({'conta': c['nome'], 'diff': _centavos_to_reais(diff, 0.0)})
            matriz_coerencia.append({
                'area': 'Contas x lançamentos pagos x transferências',
                'status': 'OK' if not contas_div else 'REVISAR',
                'detalhe': 'Saldos matemáticos conferem com o extrato.' if not contas_div else f"{len(contas_div)} conta(s) com saldo divergente do cálculo do extrato.",
                'impacto': 'Afeta saldo disponível e leitura do caixa.' if contas_div else 'Base de caixa consistente.',
                'acao_tipo': 'post' if contas_div else 'link',
                'acao_label': 'Recalcular saldos' if contas_div else 'Abrir contas',
                'acao_url': url_for('dashboard.auditoria_recalcular_saldos') if contas_div else url_for('contas.conta_cartao'),
            })

            cart_alert = sum(1 for x in check_cartoes if not x['ok'])
            matriz_coerencia.append({
                'area': 'Cartões x faturas x pagamentos',
                'status': 'OK' if cart_alert == 0 else 'REVISAR',
                'detalhe': 'Pagamentos e faturas estão alinhados nesta competência.' if cart_alert == 0 else f"{cart_alert} cartão(ões) com diferença entre fatura e pagamento em {mes_chk}.",
                'impacto': 'Afeta limite disponível e leitura do cartão.' if cart_alert else 'Leitura de limite e fatura consistente.',
                'acao_tipo': 'link',
                'acao_label': 'Abrir faturas',
                'acao_url': url_for('contas.faturas', mes=mes_chk),
            })

            rec_alert = int(implantacao_resumo.get('recorrencias_alertas') or 0)
            matriz_coerencia.append({
                'area': 'Recorrências implantadas x mês-base operacional',
                'status': 'OK' if rec_alert == 0 else 'REVISAR',
                'detalhe': 'Recorrências implantadas refletiram corretamente no mês-base.' if rec_alert == 0 else f"{rec_alert} recorrência(s) implantadas sem reflexo coerente no mês-base.",
                'impacto': 'Afeta orçamento, alertas e projeção do mês.' if rec_alert else 'Planejamento usa a base recorrente correta.',
                'acao_tipo': 'link',
                'acao_label': 'Ver recorrências',
                'acao_url': '#coerencia-implantacao',
            })

            cont_alert = int(implantacao_resumo.get('contratos_alertas') or 0)
            matriz_coerencia.append({
                'area': 'Contratos x obrigações do mês x patrimônio',
                'status': 'OK' if cont_alert == 0 else 'REVISAR',
                'detalhe': 'Contratos implantados têm obrigação do mês coerente.' if cont_alert == 0 else f"{cont_alert} contrato(s) com reflexo incoerente entre obrigação do mês e status atual.",
                'impacto': 'Afeta passivo mensal, patrimônio e projeção.' if cont_alert else 'Passivo contratual consistente.',
                'acao_tipo': 'link',
                'acao_label': 'Ver contratos',
                'acao_url': '#coerencia-implantacao',
            })

            impl_alert = sum(1 for x in implantacao_contas if not x['ok']) + sum(1 for x in implantacao_cartoes if not x['ok'])
            matriz_coerencia.append({
                'area': 'Implantação inicial x operação atual',
                'status': 'OK' if impl_alert == 0 else 'REVISAR',
                'detalhe': 'Snapshot inicial segue compatível com a operação atual.' if impl_alert == 0 else f"{impl_alert} item(ns) da implantação inicial precisam de revisão ou reaplicação.",
                'impacto': 'Afeta a fotografia inicial e auditoria histórica.' if impl_alert else 'Fotografia inicial consistente.',
                'acao_tipo': 'link',
                'acao_label': 'Abrir implantação',
                'acao_url': url_for('config.implantacao_inicial'),
            })

            # custo fixo/projeção: recorrentes ativos + contratos do mês + faturas abertas de implantação
            try:
                rec_fix_cent = int((conn.execute(
                    "SELECT COALESCE(SUM(ABS(valor)),0) AS t FROM lancamentos WHERE usuario_id=? AND COALESCE(realizado,'SIM')='NAO' AND COALESCE(valor,0)<0 AND COALESCE(tags,'') LIKE '%implantacao:%' AND substr(COALESCE(data_competencia,''),1,7)=?",
                    (uid, mes_chk),
                ).fetchone() or {'t': 0})['t'] or 0)
            except Exception:
                rec_fix_cent = 0
            proj_alert = 1 if (rec_alert or cont_alert) and rec_fix_cent <= 0 else 0
            matriz_coerencia.append({
                'area': 'Orçamento/projeção x implantação',
                'status': 'OK' if proj_alert == 0 else 'REVISAR',
                'detalhe': 'O planejamento já tem base suficiente para o mês.' if proj_alert == 0 else 'Há itens implantados sem reflexo suficiente na base usada pelo planejamento.',
                'impacto': 'Afeta projeção do caixa e leitura do mês.' if proj_alert else 'Projeção inicial consistente com a implantação.',
                'acao_tipo': 'link',
                'acao_label': 'Abrir planejamento',
                'acao_url': url_for('orcamento.orcamento'),
            })
        except Exception as e:
            _log.warning('[auditoria] matriz coerencia: %s', e)

        return render_template(
            'auditoria.html', mes=mes_chk, sem_cat=sem_cat, vencidos=vencidos,
            duplicados=[dict(r) for r in duplicados], check_cartoes=check_cartoes,
            implantacao_contas=implantacao_contas, implantacao_cartoes=implantacao_cartoes,
            implantacao_recorrencias_aud=implantacao_recorrencias_aud,
            implantacao_contratos_aud=implantacao_contratos_aud,
            implantacao_resumo=implantacao_resumo,
            matriz_coerencia=matriz_coerencia,
            explicacao_vencidos='Mostra apenas contas, pix e saídas diretas pendentes já vencidas. Compras no cartão ficam em Faturas.',
            app_version=APP_VERSION,
        )




@bp.route("/auditoria/implantacao/recorrencia/reaplicar", methods=["POST"])
@login_required
def auditoria_implantacao_reaplicar_recorrencia():
    uid = int(current_user.id)
    recorrente_id = int((request.form.get("recorrente_id") or "0").strip() or 0)
    mes = (request.form.get("mes") or "").strip()[:7]
    if recorrente_id <= 0:
        flash("Recorrência inválida para reaplicar.", "warning")
        return redirect(url_for("dashboard.auditoria", mes=mes or None))
    with get_db_connection() as conn:
        _ensure_implantacao_schema(conn)
        snap = conn.execute(
            "SELECT * FROM implantacao_recorrentes_snapshot WHERE usuario_id=? AND recorrente_id=?",
            (uid, recorrente_id),
        ).fetchone()
        rec = conn.execute("SELECT id FROM recorrentes WHERE id=? AND usuario_id=?", (recorrente_id, uid)).fetchone()
        if not snap or not rec:
            flash("Snapshot da recorrência não encontrado.", "warning")
            return redirect(url_for("dashboard.auditoria", mes=mes or None))
        competencia = mes if len(mes) == 7 else str(snap["data_base"] or date.today().isoformat())[:7]
        status_mes = str(snap["status_mes"] or "pendente").strip().lower()
        ativo = 0 if status_mes == "pausado" else 1
        conn.execute("UPDATE recorrentes SET ativo=? WHERE id=? AND usuario_id=?", (ativo, recorrente_id, uid))
        _resetar_execucoes_recorrente_mes(conn, uid, recorrente_id, competencia)
        try:
            gerar_recorrentes_do_mes(conn, uid, competencia)
        except Exception as e:
            _log.warning("[auditoria] reaplicar recorrencia %s/%s: %s", uid, recorrente_id, e)
        if status_mes == "pago":
            lancs = conn.execute(
                "SELECT l.id FROM lancamentos l JOIN recorrentes_execucoes e ON e.lancamento_id=l.id WHERE e.recorrente_id=? AND e.usuario_id=? AND (e.ano_mes=? OR e.ano_mes LIKE ?) ORDER BY l.id DESC",
                (recorrente_id, uid, competencia, f"{competencia}%"),
            ).fetchall()
            for l in lancs:
                conn.execute(
                    "UPDATE lancamentos SET realizado='SIM', data_pagamento=COALESCE(data_pagamento, COALESCE(vencimento, data_competencia)) WHERE id=? AND usuario_id=?",
                    (int(l["id"]), uid),
                )
        elif status_mes == "pausado":
            lancs = conn.execute(
                "SELECT l.id, e.id AS exec_id FROM lancamentos l JOIN recorrentes_execucoes e ON e.lancamento_id=l.id WHERE e.recorrente_id=? AND e.usuario_id=? AND (e.ano_mes=? OR e.ano_mes LIKE ?)",
                (recorrente_id, uid, competencia, f"{competencia}%"),
            ).fetchall()
            for l in lancs:
                conn.execute("DELETE FROM recorrentes_execucoes WHERE id=?", (int(l["exec_id"]),))
                conn.execute("DELETE FROM lancamentos WHERE id=? AND usuario_id=?", (int(l["id"]), uid))
        conn.commit()
    flash("Reflexo da recorrência reaplicado para o mês-base.", "success")
    return redirect(url_for("dashboard.auditoria", mes=competencia))


@bp.route("/auditoria/implantacao/contrato/ajustar", methods=["POST"])
@login_required
def auditoria_implantacao_ajustar_contrato():
    uid = int(current_user.id)
    tipo = (request.form.get("tipo") or "").strip().lower()
    contrato_id = int((request.form.get("contrato_id") or "0").strip() or 0)
    mes = (request.form.get("mes") or "").strip()[:7]
    if tipo not in {"financiamento", "consorcio"} or contrato_id <= 0:
        flash("Contrato inválido para ajuste.", "warning")
        return redirect(url_for("dashboard.auditoria", mes=mes or None))
    with get_db_connection() as conn:
        _ensure_implantacao_schema(conn)
        if tipo == "financiamento":
            snap = conn.execute("SELECT * FROM implantacao_financiamentos_snapshot WHERE usuario_id=? AND financiamento_id=?", (uid, contrato_id)).fetchone()
            row = conn.execute("SELECT * FROM financiamentos WHERE id=? AND usuario_id=?", (contrato_id, uid)).fetchone()
            if not snap or not row:
                flash("Financiamento não encontrado para ajuste.", "warning")
                return redirect(url_for("dashboard.auditoria", mes=mes or None))
            competencia = mes if len(mes) == 7 else str(snap["data_base"] or date.today().isoformat())[:7]
            info = _cfg_enrich_financiamento(row)
            status = str(info.get("status") or "EM_ANDAMENTO").upper()
            ativo = int(row["ativo"] or 0) == 1 if "ativo" in row.keys() else True
            if status in {"PAUSADO", "QUITADO"} or not ativo:
                _remover_lancamento_contrato_mes(conn, uid, tipo="financiamento", contrato_id=contrato_id, competencia=competencia)
                msg = "Obrigação do financiamento removida do mês-base."
            else:
                valor_cent = int(round(float(info.get("prestacao_atual") or 0) * 100))
                desc_nome = str(info.get("nome") or snap["nome"] or "Financiamento")
                meio = f"conta_{int(row['id_conta'])}" if ("id_conta" in row.keys() and row["id_conta"]) else "dinheiro"
                id_categoria = int(row["id_categoria"]) if ("id_categoria" in row.keys() and row["id_categoria"]) else None
                _garantir_lancamento_contrato_mes(conn, uid, tipo="financiamento", contrato_id=contrato_id, competencia=competencia, descricao=f"Parcela financiamento: {desc_nome}", valor_centavos=valor_cent, data_base=str(snap["data_base"] or date.today().isoformat()), meio=meio, id_categoria=id_categoria)
                msg = "Obrigação do financiamento recalculada no mês-base."
        else:
            snap = conn.execute("SELECT * FROM implantacao_consorcios_snapshot WHERE usuario_id=? AND consorcio_id=?", (uid, contrato_id)).fetchone()
            row = conn.execute("SELECT * FROM consorcios WHERE id=? AND usuario_id=?", (contrato_id, uid)).fetchone()
            if not snap or not row:
                flash("Consórcio não encontrado para ajuste.", "warning")
                return redirect(url_for("dashboard.auditoria", mes=mes or None))
            competencia = mes if len(mes) == 7 else str(snap["data_base"] or date.today().isoformat())[:7]
            info = _cfg_enrich_consorcio(row)
            status = str(info.get("status") or "EM_ANDAMENTO").upper()
            ativo = int(row["ativo"] or 0) == 1 if "ativo" in row.keys() else True
            total_p = int(info.get("total_parcelas") or 0)
            parcela_atual = int(info.get("parcela_atual") or 0)
            if status in {"PAUSADO", "QUITADO"} or not ativo or (total_p and parcela_atual >= total_p):
                _remover_lancamento_contrato_mes(conn, uid, tipo="consorcio", contrato_id=contrato_id, competencia=competencia)
                msg = "Obrigação do consórcio removida do mês-base."
            else:
                valor_cent = int(round(float(info.get("parcela_valor") or 0) * 100))
                desc_nome = str(info.get("nome") or snap["nome"] or "Consórcio")
                meio = f"conta_{int(row['id_conta'])}" if ("id_conta" in row.keys() and row["id_conta"]) else "dinheiro"
                id_categoria = int(row["id_categoria"]) if ("id_categoria" in row.keys() and row["id_categoria"]) else None
                _garantir_lancamento_contrato_mes(conn, uid, tipo="consorcio", contrato_id=contrato_id, competencia=competencia, descricao=f"Parcela consórcio: {desc_nome}", valor_centavos=valor_cent, data_base=str(snap["data_base"] or date.today().isoformat()), meio=meio, id_categoria=id_categoria)
                msg = "Obrigação do consórcio recalculada no mês-base."
        conn.commit()
    flash(msg, "success")
    return redirect(url_for("dashboard.auditoria", mes=competencia))


@bp.route("/auditoria/recalcular_saldos", methods=["POST"])
@login_required
def auditoria_recalcular_saldos():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _, _, modo_casa_eff, casa_id = _visao_where(conn, uid)
        casa_id_view = casa_id if modo_casa_eff else None
        contas = conn.execute("SELECT id FROM contas WHERE usuario_id = ?", (uid,)).fetchall()
        today = date.today().strftime("%Y-%m-%d")
        atualizadas = 0
        for c in contas:
            conta_id = int(c["id"])
            novo_cent = _balance_conta_ate(conn, uid, conta_id, today, casa_id_view)
            conn.execute("UPDATE contas SET saldo_atual = ? WHERE id = ? AND usuario_id = ?", (int(novo_cent), conta_id, uid))
            atualizadas += 1
        conn.commit()
    flash(f"Saldos recalculados para {atualizadas} conta(s).", "success")
    return redirect(url_for("dashboard.auditoria"))
