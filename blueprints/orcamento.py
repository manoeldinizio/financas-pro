from __future__ import annotations

import logging
import re
from datetime import date, datetime

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import _ensure_user_config, get_db_connection, registrar_fallback_schema
from settings import APP_VERSION

_log = logging.getLogger(__name__)
from common import (
    _fetch_categorias_com_subs,
    _fetch_orcamentos_map,
    _fetch_realizado_map,
    _orcamento_total_por_categoria,
    _visao_where,
)
from services import _add_months, _parse_centavos, _safe_ymd, _calcular_ano_mes_fatura


bp = Blueprint("orcamento", __name__)


def _valor_mensal_recorrente_cents(valor_cents: int, frequencia: str) -> int:
    freq = (frequencia or "mensal").strip().lower()
    if freq == "semanal":
        return int(round(abs(valor_cents) * 52 / 12))
    if freq == "anual":
        return int(round(abs(valor_cents) / 12))
    return int(abs(valor_cents))


def _media_movimento_3m(conn, uid: int, sinal: str, mes_ref: str) -> float:
    meses = [_add_months(mes_ref + "-01", -i)[:7] for i in range(0, 3)]
    expr = "valor > 0" if sinal == "entrada" else "valor < 0"
    rows = conn.execute(
        f"""
        SELECT strftime('%Y-%m', COALESCE(data_pagamento, data_competencia)) AS ym,
               COALESCE(SUM(ABS(valor)),0) AS total
          FROM lancamentos
         WHERE usuario_id = ?
           AND COALESCE(realizado,'SIM') = 'SIM'
           AND {expr}
           AND strftime('%Y-%m', COALESCE(data_pagamento, data_competencia)) IN (?, ?, ?)
         GROUP BY ym
        """,
        (uid, meses[0], meses[1], meses[2]),
    ).fetchall()
    mapa = {r['ym']: (r['total'] or 0) / 100 for r in rows}
    return round(sum(float(mapa.get(m, 0.0) or 0.0) for m in meses) / 3.0, 2)


def _snapshot_cols(conn, table: str) -> set[str]:
    try:
        cols = {str(r['name']) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
        expected = {
            'implantacao_inicial': {'data_base'},
            'implantacao_contas_snapshot': {'saldo_inicial', 'saldo_disponivel'},
            'implantacao_cartoes_snapshot': {'fatura_aberta', 'mes_fatura_aberta'},
            'implantacao_recorrentes_snapshot': {'valor', 'natureza', 'meio_pagamento', 'status_mes'},
            'implantacao_financiamentos_snapshot': {'financiamento_id', 'status'},
            'implantacao_dividas_snapshot': {'patrimonio_id', 'status'},
        }.get(table)
        if expected and cols:
            missing = sorted(expected - cols)
            if missing:
                registrar_fallback_schema(
                    f'orcamento:{table}:{"|".join(missing)}',
                    f'Fallback de schema antigo no orçamento para {table}: colunas ausentes {", ".join(missing)}',
                )
        return cols
    except Exception:
        return set()


def _sum_implantacao_recorrentes_cents(conn, uid: int) -> dict:
    cols = _snapshot_cols(conn, 'implantacao_recorrentes_snapshot')
    if not {'valor', 'status_mes'}.issubset(cols):
        return {'entradas': 0, 'saidas': 0, 'debito_auto': 0}
    entradas = saidas = debito_auto = 0
    try:
        rows = conn.execute(
            "SELECT valor, natureza, meio_pagamento, status_mes FROM implantacao_recorrentes_snapshot WHERE usuario_id = ?",
            (uid,),
        ).fetchall()
        for r in rows:
            status = str(r['status_mes'] or 'pendente').strip().lower()
            if status == 'pausado':
                continue
            valor = int(r['valor'] or 0)
            if valor > 0:
                entradas += valor
            elif valor < 0:
                saidas += abs(valor)
                if str(r['meio_pagamento'] or '').startswith('conta_'):
                    debito_auto += abs(valor)
    except Exception as e:
        _log.warning('[orcamento] snapshot recorrentes uid=%s: %s', uid, e)
    return {'entradas': entradas, 'saidas': saidas, 'debito_auto': debito_auto}


def _sum_contratos_mensais_cents(conn, uid: int) -> int:
    total = 0
    try:
        fin_cols = _snapshot_cols(conn, 'implantacao_financiamentos_snapshot')
        if 'financiamento_id' in fin_cols:
            rows = conn.execute(
                "SELECT f.id, f.pv, f.taxa_mes, f.prazo, f.sistema, f.data_inicio, f.parcelas_pagas, COALESCE(s.status, f.status, 'EM_ANDAMENTO') AS status FROM financiamentos f LEFT JOIN implantacao_financiamentos_snapshot s ON s.financiamento_id = f.id AND s.usuario_id = f.usuario_id WHERE f.usuario_id = ?",
                (uid,),
            ).fetchall()
            for r in rows:
                status = str(r['status'] or 'EM_ANDAMENTO').upper()
                if status in {'PAUSADO', 'QUITADO'}:
                    continue
                pv = int(r['pv'] or 0) / 100.0
                taxa = float(r['taxa_mes'] or 0)
                prazo = int(r['prazo'] or 0)
                if pv <= 0 or prazo <= 0:
                    continue
                sistema = str(r['sistema'] or 'PRICE').upper()
                if sistema == 'SAC':
                    amort = pv / prazo
                    prestacao = amort + (pv * (taxa / 100.0))
                elif taxa <= 0:
                    prestacao = pv / prazo
                else:
                    rtx = taxa / 100.0
                    prestacao = pv * (rtx * (1 + rtx) ** prazo) / ((1 + rtx) ** prazo - 1)
                total += int(round(max(0.0, prestacao) * 100))
    except Exception as e:
        _log.warning('[orcamento] contratos financiamento uid=%s: %s', uid, e)
    try:
        rows = conn.execute(
            "SELECT parcela_valor, COALESCE(status,'EM_ANDAMENTO') AS status, COALESCE(id_recorrente,0) AS id_recorrente FROM consorcios WHERE usuario_id = ?",
            (uid,),
        ).fetchall()
        for r in rows:
            status = str(r['status'] or 'EM_ANDAMENTO').upper()
            if status in {'PAUSADO', 'QUITADO'}:
                continue
            if int(r['id_recorrente'] or 0) > 0:
                continue
            total += abs(int(r['parcela_valor'] or 0))
    except Exception as e:
        _log.warning('[orcamento] contratos consorcio uid=%s: %s', uid, e)
    try:
        div_cols = _snapshot_cols(conn, 'implantacao_dividas_snapshot')
        if {'patrimonio_id', 'status'}.issubset(div_cols):
            rows = conn.execute(
                "SELECT p.valor, COALESCE(s.status,'EM_ANDAMENTO') AS status FROM implantacao_dividas_snapshot s JOIN patrimonio p ON p.id = s.patrimonio_id AND p.usuario_id = s.usuario_id WHERE s.usuario_id = ?",
                (uid,),
            ).fetchall()
            for r in rows:
                if str(r['status'] or 'EM_ANDAMENTO').upper() in {'PAUSADO', 'QUITADO'}:
                    continue
                total += max(0, int(r['valor'] or 0))
    except Exception as e:
        _log.warning('[orcamento] contratos dividas uid=%s: %s', uid, e)
    return int(total)


def _implantacao_contexto(conn, uid: int, mes_ref: str) -> dict:
    ctx = {
        'usa_implantacao': False,
        'saldo_base_implantacao': 0.0,
        'faturas_implantadas': 0.0,
        'contratos_mensais': 0.0,
        'entradas_snapshot': 0.0,
        'saidas_snapshot': 0.0,
        'debito_auto_snapshot': 0.0,
    }
    try:
        if not _snapshot_cols(conn, 'implantacao_inicial'):
            return ctx
        base = conn.execute("SELECT data_base FROM implantacao_inicial WHERE usuario_id = ?", (uid,)).fetchone()
        if not base or not base['data_base']:
            return ctx
        ctx['usa_implantacao'] = True
        conta_cols = _snapshot_cols(conn, 'implantacao_contas_snapshot')
        saldo_expr = 'COALESCE(saldo_disponivel, saldo_inicial, 0)' if 'saldo_disponivel' in conta_cols else 'COALESCE(saldo_inicial,0)'
        row = conn.execute(f"SELECT COALESCE(SUM({saldo_expr}),0) AS total FROM implantacao_contas_snapshot WHERE usuario_id = ?", (uid,)).fetchone()
        ctx['saldo_base_implantacao'] = round((int(row['total'] or 0) / 100.0), 2) if row else 0.0
        cart_cols = _snapshot_cols(conn, 'implantacao_cartoes_snapshot')
        if 'fatura_aberta' in cart_cols:
            total_impl = 0
            rows = conn.execute(
                "SELECT s.*, c.dia_fechamento, c.dia_vencimento FROM implantacao_cartoes_snapshot s LEFT JOIN cartoes c ON c.id = s.cartao_id AND c.usuario_id = s.usuario_id WHERE s.usuario_id = ?",
                (uid,),
            ).fetchall()
            for r in rows:
                try:
                    bruto = max(0, int(r['fatura_aberta'] or 0))
                except Exception:
                    bruto = 0
                if bruto <= 0:
                    continue
                mes_snapshot = str(r['mes_fatura_aberta'] or '').strip()[:7]
                if not (len(mes_snapshot) == 7 and mes_snapshot[4] == '-'):
                    data_base_cartao = _safe_ymd(r['data_base']) or (base['data_base'][:10] if base and base['data_base'] else date.today().isoformat())
                    try:
                        mes_snapshot = _calcular_ano_mes_fatura(data_base_cartao, int(r['dia_fechamento'] or 1), int(r['dia_vencimento'] or 10))
                    except Exception:
                        mes_snapshot = data_base_cartao[:7]
                if mes_ref >= mes_snapshot:
                    total_impl += bruto
            ctx['faturas_implantadas'] = round(total_impl / 100.0, 2)
        rec = _sum_implantacao_recorrentes_cents(conn, uid)
        ctx['entradas_snapshot'] = round(rec['entradas'] / 100.0, 2)
        ctx['saidas_snapshot'] = round(rec['saidas'] / 100.0, 2)
        ctx['debito_auto_snapshot'] = round(rec['debito_auto'] / 100.0, 2)
        ctx['contratos_mensais'] = round(_sum_contratos_mensais_cents(conn, uid) / 100.0, 2)
    except Exception as e:
        _log.warning('[orcamento] contexto implantacao uid=%s: %s', uid, e)
    return ctx


def _calcular_planejamento_resumo(conn, uid: int, mes_ref: str) -> dict:
    media_entradas = _media_movimento_3m(conn, uid, "entrada", mes_ref)
    media_saidas = _media_movimento_3m(conn, uid, "saida", mes_ref)
    implantacao_ctx = _implantacao_contexto(conn, uid, mes_ref)

    recorrentes_fixos = 0.0
    entradas_recorrentes = 0.0
    debito_automatico = 0.0
    try:
        rows = conn.execute(
            "SELECT valor, frequencia, debito_automatico FROM recorrentes WHERE usuario_id = ? AND COALESCE(ativo,1) = 1",
            (uid,),
        ).fetchall()
        for r in rows:
            valor_mes = _valor_mensal_recorrente_cents(int(r['valor'] or 0), r['frequencia'] if 'frequencia' in r.keys() else 'mensal') / 100
            if float(r['valor'] or 0) > 0:
                entradas_recorrentes += abs(valor_mes)
            if float(r['valor'] or 0) < 0:
                recorrentes_fixos += abs(valor_mes)
                if int(r['debito_automatico'] or 0) == 1:
                    debito_automatico += abs(valor_mes)
    except Exception as e:
        _log.warning('[orcamento] resumo recorrentes uid=%s: %s', uid, e)

    if media_entradas <= 0 and entradas_recorrentes > 0:
        media_entradas = round(entradas_recorrentes, 2)
    if media_entradas <= 0 and implantacao_ctx['entradas_snapshot'] > 0:
        media_entradas = implantacao_ctx['entradas_snapshot']

    recorrentes_fixos = round(recorrentes_fixos + float(implantacao_ctx['contratos_mensais'] or 0.0), 2)
    if recorrentes_fixos <= 0 and implantacao_ctx['saidas_snapshot'] > 0:
        recorrentes_fixos = round(float(implantacao_ctx['saidas_snapshot']) + float(implantacao_ctx['contratos_mensais'] or 0.0), 2)

    debito_automatico = round(debito_automatico + float(implantacao_ctx['debito_auto_snapshot'] or 0.0), 2)
    media_saidas = max(media_saidas, recorrentes_fixos)
    if media_saidas <= 0 and implantacao_ctx['saidas_snapshot'] > 0:
        media_saidas = round(float(implantacao_ctx['saidas_snapshot']) + float(implantacao_ctx['contratos_mensais'] or 0.0), 2)

    folga = round(media_entradas - recorrentes_fixos, 2)
    gasto_semanal = round(max(0.0, folga) / 4.35, 2)
    comprometimento_pct = round((recorrentes_fixos / media_entradas * 100.0), 1) if media_entradas > 0 else 0.0
    return {
        'media_entradas': round(media_entradas, 2),
        'media_saidas': round(media_saidas, 2),
        'recorrentes_fixos': round(recorrentes_fixos, 2),
        'debito_automatico': round(debito_automatico, 2),
        'contratos_mensais': round(float(implantacao_ctx['contratos_mensais'] or 0.0), 2),
        'faturas_implantadas': round(float(implantacao_ctx['faturas_implantadas'] or 0.0), 2),
        'saldo_base_implantacao': round(float(implantacao_ctx['saldo_base_implantacao'] or 0.0), 2),
        'usa_implantacao': bool(implantacao_ctx['usa_implantacao']),
        'folga_planejada': folga,
        'gasto_semanal_sugerido': gasto_semanal,
        'comprometimento_pct': comprometimento_pct,
    }


def _calcular_projecao_trimestral(conn, uid: int, mes_ref: str, resumo: dict | None = None) -> list[dict]:
    resumo = resumo or _calcular_planejamento_resumo(conn, uid, mes_ref)
    media_entradas = float(resumo.get('media_entradas') or 0.0)
    media_saidas = max(float(resumo.get('media_saidas') or 0.0), float(resumo.get('recorrentes_fixos') or 0.0))
    faturas_implantadas = float(resumo.get('faturas_implantadas') or 0.0)
    proj = []
    for i in range(0, 3):
        ym = _add_months(mes_ref + '-01', i)[:7]
        entradas = round(media_entradas, 2)
        saidas = round(media_saidas + (faturas_implantadas if i == 0 else 0.0), 2)
        proj.append({
            'mes': ym,
            'entradas': entradas,
            'saidas': saidas,
            'saldo': round(entradas - saidas, 2),
            'inclui_fatura_implantada': bool(i == 0 and faturas_implantadas > 0),
        })
    return proj


@bp.route("/orcamento", methods=["GET", "POST"])

@login_required
def orcamento():
    uid = int(current_user.id)
    mes = request.args.get("mes") or datetime.now().strftime("%Y-%m")

    with get_db_connection() as conn:
        cfg = _ensure_user_config(conn, uid)

        if request.method == "POST":
            mes = (request.form.get("mes") or mes).strip()
            acao = (request.form.get("acao") or "").strip()

            # Ação: copiar metas do mês anterior
            if acao == "copiar_mes_anterior" and re.fullmatch(r"\d{4}-\d{2}", mes):
                prev = _add_months(mes + "-01", -1)[:7]
                rows_prev = conn.execute(
                    "SELECT id_categoria, id_subcategoria, valor FROM orcamentos WHERE usuario_id = ? AND ano_mes = ?",
                    (uid, prev),
                ).fetchall()

                # FIX UX-002: Feedback real caso o mês anterior esteja vazio
                if not rows_prev:
                    flash(f"Nenhuma meta encontrada em {prev} para copiar.", "info")
                    return redirect(url_for("orcamento.orcamento", mes=mes))

                for r in rows_prev:
                    cid = int(r["id_categoria"])
                    sid = r["id_subcategoria"]
                    val = int(r["valor"] or 0)

                    if sid is None:
                        existing = conn.execute(
                            "SELECT id FROM orcamentos WHERE usuario_id=? AND ano_mes=? AND id_categoria=? AND id_subcategoria IS NULL",
                            (uid, mes, cid),
                        ).fetchone()
                        if existing:
                            conn.execute("UPDATE orcamentos SET valor=? WHERE id=?", (val, existing["id"]))
                        else:
                            conn.execute(
                                "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) VALUES (?, ?, ?, NULL, ?)",
                                (uid, mes, cid, val),
                            )
                    else:
                        conn.execute(
                            "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) "
                            "VALUES (?, ?, ?, ?, ?) "
                            "ON CONFLICT(usuario_id, ano_mes, id_categoria, id_subcategoria) DO UPDATE SET valor=excluded.valor",
                            (uid, mes, cid, int(sid), val),
                        )

                conn.commit()
                flash(f"Metas copiadas de {prev} para {mes}.", "success")
                return redirect(url_for("orcamento.orcamento", mes=mes))

            # ── NOVO v21: Preenchimento Preditivo Ponderado ───────────────────
            if acao == "preencher_preditivo" and re.fullmatch(r"\d{4}-\d{2}", mes):
                from services_v21_additions import orcamento_preditivo_ponderado
                sugestoes = orcamento_preditivo_ponderado(conn, uid, mes)
                inseridos = 0
                for cid, val in sugestoes.items():
                    if val <= 0:
                        continue
                    # Só preenche se ainda não houver valor definido
                    existing = conn.execute(
                        "SELECT id, valor FROM orcamentos WHERE usuario_id=? AND ano_mes=? "
                        "AND id_categoria=? AND id_subcategoria IS NULL",
                        (uid, mes, cid),
                    ).fetchone()
                    if existing and int(existing["valor"] or 0) != 0:
                        continue  # já preenchido, preserva
                    if existing:
                        conn.execute("UPDATE orcamentos SET valor=? WHERE id=?", (val, existing["id"]))
                    else:
                        conn.execute(
                            "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) "
                            "VALUES (?, ?, ?, NULL, ?)",
                            (uid, mes, cid, val),
                        )
                    inseridos += 1
                conn.commit()
                if inseridos > 0:
                    flash(f"✨ Previsão Inteligente: {inseridos} categoria(s) preenchida(s) automaticamente para {mes}.", "success")
                else:
                    flash("✨ Previsão Inteligente: O orçamento já estava preenchido ou não há dados suficientes.", "info")
                return redirect(url_for("orcamento.orcamento", mes=mes))

            # Atualiza configuração
            incluir_pendentes_flag = 1 if request.form.get("incluir_pendentes") else 0
            conn.execute(
                "UPDATE configuracoes SET incluir_pendentes_orcamento = ? WHERE usuario_id = ?",
                (incluir_pendentes_flag, uid),
            )

            # FIX SEC-001: Valida se as categorias/subs enviadas no form realmente pertencem a este usuário ou são globais
            valid_cats = {r["id"] for r in conn.execute("SELECT id FROM categorias WHERE (usuario_id=? OR usuario_id IS NULL)", (uid,)).fetchall()}
            valid_subs = {r["id"]: r["id_categoria"] for r in conn.execute("SELECT id, id_categoria FROM subcategorias WHERE (usuario_id=? OR usuario_id IS NULL)", (uid,)).fetchall()}

            # Salvar metas (categoria e sub)
            for k, v in request.form.items():
                if not k.startswith("orc_"):
                    continue

                raw = (v or "").strip()
                # FIX UX-001: Impede metas negativas forçando valor absoluto
                val = abs(_parse_centavos(raw)) if raw else 0

                if k.startswith("orc_cat_"):
                    cat_id = int(k.split("_")[-1])
                    if cat_id not in valid_cats:
                        continue
                        
                    existing = conn.execute(
                        "SELECT id FROM orcamentos WHERE usuario_id=? AND ano_mes=? AND id_categoria=? AND id_subcategoria IS NULL",
                        (uid, mes, cat_id),
                    ).fetchone()
                    
                    if existing:
                        # FIX DB-001: Se o usuário zerou a meta, apagamos do banco para economizar espaço
                        if val == 0:
                            conn.execute("DELETE FROM orcamentos WHERE id=?", (existing["id"],))
                        else:
                            conn.execute("UPDATE orcamentos SET valor=? WHERE id=?", (val, existing["id"]))
                    elif val > 0:
                        conn.execute(
                            "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) VALUES (?, ?, ?, NULL, ?)",
                            (uid, mes, cat_id, val),
                        )

                elif k.startswith("orc_sub_"):
                    sid = int(k.split("_")[-1])
                    if sid not in valid_subs:
                        continue
                        
                    # FIX DB-001: Limpeza automática do banco se zerar a subcategoria
                    if val == 0:
                        conn.execute("DELETE FROM orcamentos WHERE usuario_id=? AND ano_mes=? AND id_categoria=? AND id_subcategoria=?", (uid, mes, valid_subs[sid], sid))
                    else:
                        conn.execute(
                            "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) "
                            "VALUES (?, ?, ?, ?, ?) "
                            "ON CONFLICT(usuario_id, ano_mes, id_categoria, id_subcategoria) DO UPDATE SET valor=excluded.valor",
                            (uid, mes, valid_subs[sid], sid, val),
                        )

            conn.commit()
            flash("Orçamento atualizado!", "success")
            return redirect(url_for("orcamento.orcamento", mes=mes))

        # GET
        incluir_pendentes = bool(cfg.get("incluir_pendentes_orcamento", 1))
        categorias = _fetch_categorias_com_subs(conn, uid)
        orc_map = _fetch_orcamentos_map(conn, uid, mes)
        _, __, modo_casa, casa_id = _visao_where(conn, uid)
        real_map = _fetch_realizado_map(conn, uid, mes, incluir_pendentes, casa_id if modo_casa else None)
        orc_cat_total = _orcamento_total_por_categoria(categorias, orc_map)

        total_orc_rec = total_orc_desp = total_real_rec = total_real_desp = 0.0
        for c in categorias:
            cid = int(c["id"])
            tipo = c.get("tipo")
            orc_cat = float(orc_cat_total.get(cid, 0.0) or 0.0)
            # "real_map" é indexado por (id_categoria, id_subcategoria). Para o total da categoria,
            # somamos o valor da própria categoria (sid=None) e todas as subcategorias.
            real_cat = float(real_map.get((cid, None), 0.0) or 0.0)
            for s in c.get("subs", []) or []:
                try:
                    real_cat += float(real_map.get((cid, int(s["id"])), 0.0) or 0.0)
                except Exception as _e:
                    _log.debug("[orcamento] real_cat sub id=%s: %s", s.get("id"), _e)
                    continue
            if tipo == "Receita":
                total_orc_rec += orc_cat
                total_real_rec += real_cat
            else:
                total_orc_desp += abs(orc_cat)
                total_real_desp += abs(real_cat)

        try:
            planejamento_resumo = _calcular_planejamento_resumo(conn, uid, mes)
            projecao_trimestral = _calcular_projecao_trimestral(conn, uid, mes, planejamento_resumo)
        except Exception as e:
            _log.exception("[orcamento] Falha ao calcular resumo/projeção do planejamento uid=%s mes=%s: %s", uid, mes, e)
            planejamento_resumo = {
                'media_entradas': 0.0,
                'media_saidas': 0.0,
                'recorrentes_fixos': 0.0,
                'debito_automatico': 0.0,
                'folga_planejada': 0.0,
                'gasto_semanal_sugerido': 0.0,
                'comprometimento_pct': 0.0,
            }
            projecao_trimestral = []
        categorias_orcamento = [k for k, v in orc_map.items() if float(v or 0) > 0]

        return render_template(
            "orcamento.html",
            app_version=APP_VERSION,
            mes=mes,
            categorias=categorias,
            categorias_orcamento=categorias_orcamento,
            orc_map=orc_map,
            real_map=real_map,
            orc_cat_total=orc_cat_total,
            incluir_pendentes=incluir_pendentes,
            total_orc_rec=total_orc_rec,
            total_orc_desp=total_orc_desp,
            total_real_rec=total_real_rec,
            total_real_desp=total_real_desp,
            planejamento_resumo=planejamento_resumo,
            projecao_trimestral=projecao_trimestral,
        )


# ── NOVO v21: API para sugestão preditiva por categoria ──────────────────────
@bp.route("/api/orcamento/sugestao_preditiva")
@login_required
def api_sugestao_preditiva():
    """Retorna sugestão preditiva ponderada para uma categoria específica.
    Query params: cat_id (int), mes (YYYY-MM)
    """
    from flask import jsonify
    from services_v21_additions import orcamento_preditivo_ponderado
    uid = int(current_user.id)
    cat_id = request.args.get("cat_id", type=int)
    mes = (request.args.get("mes") or "").strip()
    if not cat_id or not mes:
        return jsonify({"ok": False, "error": "cat_id e mes obrigatórios"}), 400
    with get_db_connection() as conn:
        sugestoes = orcamento_preditivo_ponderado(conn, uid, mes)
    valor = sugestoes.get(cat_id, 0)
    return jsonify({
        "ok": True,
        "cat_id": cat_id,
        "mes": mes,
        "valor_centavos": valor,
        "valor_reais": round(valor / 100, 2),
    })

def _gerar_projecao_orcamento_ia(conn, uid: int, mes_alvo: str):
    cfg = _ensure_user_config(conn, uid)
    hoje = datetime.now()
    meses = [_add_months(hoje.strftime("%Y-%m") + "-01", -i)[:7] for i in range(1, 4)]
    rows = conn.execute(
        """
        SELECT c.id AS cat_id,
               c.nome AS cat_nome,
               COUNT(DISTINCT sub.ym) AS meses_com_dados,
               AVG(sub.total_mes) AS media_mensal,
               MAX(sub.total_mes) AS max_mes,
               MIN(sub.total_mes) AS min_mes
          FROM categorias c
          JOIN (
                SELECT id_categoria,
                       strftime('%Y-%m', COALESCE(data_pagamento, data_competencia)) AS ym,
                       SUM(ABS(valor)) AS total_mes
                  FROM lancamentos
                 WHERE usuario_id = ?
                   AND strftime('%Y-%m', COALESCE(data_pagamento, data_competencia)) IN (?, ?, ?)
                   AND valor < 0
                 GROUP BY id_categoria, ym
          ) sub ON sub.id_categoria = c.id
         WHERE c.tipo = 'Despesa' AND (c.usuario_id = ? OR c.usuario_id IS NULL)
         GROUP BY c.id, c.nome
         ORDER BY media_mensal DESC
        """,
        (uid, meses[0], meses[1], meses[2], uid),
    ).fetchall()

    historico_rows = conn.execute(
        """
        SELECT id_categoria, strftime('%Y-%m', COALESCE(data_pagamento, data_competencia)) AS ym, SUM(ABS(valor)) AS total_mes
          FROM lancamentos
         WHERE usuario_id = ?
           AND strftime('%Y-%m', COALESCE(data_pagamento, data_competencia)) IN (?, ?, ?)
           AND valor < 0
         GROUP BY id_categoria, ym
        """,
        (uid, meses[0], meses[1], meses[2]),
    ).fetchall()
    historico_map = {}
    for r in historico_rows:
        historico_map.setdefault(int(r['id_categoria']), {})[r['ym']] = round((r['total_mes'] or 0) / 100, 2)

    sugestoes = []
    total_sugerido = 0
    for r in rows:
        media_cents = int(r['media_mensal'] or 0)
        valor_sug = int(round(media_cents * 1.05))
        total_sugerido += valor_sug
        hist = historico_map.get(int(r['cat_id']), {})
        sugestoes.append({
            'id_categoria': r['cat_id'],
            'categoria': r['cat_nome'],
            'nome': r['cat_nome'],
            'media_3m_cents': media_cents,
            'media_3m_reais': round(media_cents / 100, 2),
            'sugestao_cents': valor_sug,
            'sugestao_reais': round(valor_sug / 100, 2),
            'confianca': min(100, int((r['meses_com_dados'] or 0) / 3 * 100)),
            'variacao_cents': int((r['max_mes'] or 0) - (r['min_mes'] or 0)),
            'historico_3m': [hist.get(m, 0.0) for m in meses],
        })

    analise_ia = ''
    if cfg.get('ai_habilitada') and cfg.get('ai_provider') not in ('off', 'local', None):
        try:
            from blueprints.ai_services import build_ai_snapshot, gerar_resposta_assistente
            snap = build_ai_snapshot(conn, uid, hoje.strftime('%Y-%m'), cfg)
            snap['projecao_sugestoes'] = sugestoes[:10]
            res = gerar_resposta_assistente(
                f'Analise o padrão dos últimos 3 meses e projete o orçamento para {mes_alvo}. Sugira cortes específicos. Máximo 150 palavras em Markdown.',
                snap, cfg, conn=conn, uid=uid
            )
            analise_ia = res.get('resposta', '')
        except Exception as e:
            _log.warning('[orcamento] projeção IA falhou: %s', e)

    return {
        'ok': True,
        'mes_alvo': mes_alvo,
        'sugestoes': sugestoes,
        'total_sugerido_cents': total_sugerido,
        'total_sugerido_reais': round(total_sugerido / 100, 2),
        'analise_ia': analise_ia,
    }


@bp.route("/api/orcamento/projetar-ia", methods=["POST"])
@login_required
def api_projetar_orcamento_ia():
    from flask import jsonify
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    mes_alvo = (data.get('mes_alvo') or _add_months(datetime.now().strftime('%Y-%m') + '-01', 1)[:7]).strip()
    # BUG-ORC-001 FIX: Validação do formato mes_alvo para evitar SQL injection e erros de _add_months
    if not re.fullmatch(r"\d{4}-\d{2}", mes_alvo):
        return jsonify({'ok': False, 'mensagem': 'Parâmetro mes_alvo inválido. Use o formato YYYY-MM.'}), 400
    with get_db_connection() as conn:
        return jsonify(_gerar_projecao_orcamento_ia(conn, uid, mes_alvo))


@bp.route("/api/orcamento/preview_ia")
@login_required
def api_preview_orcamento_ia():
    from flask import jsonify
    uid = int(current_user.id)
    mes = (request.args.get('mes') or datetime.now().strftime('%Y-%m')).strip()
    # BUG-ORC-001 FIX: Validação do formato mes
    if not re.fullmatch(r"\d{4}-\d{2}", mes):
        return jsonify({'ok': False, 'mensagem': 'Parâmetro mes inválido. Use o formato YYYY-MM.'}), 400
    with get_db_connection() as conn:
        return jsonify(_gerar_projecao_orcamento_ia(conn, uid, mes))


@bp.route("/api/orcamento/definir", methods=["POST"])
@login_required
def api_definir_orcamento():
    from flask import jsonify
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    mes = (data.get('mes') or datetime.now().strftime('%Y-%m')).strip()
    id_categoria = int(data.get('id_categoria') or 0)
    valor = int(data.get('valor_centavos') or 0)
    if not id_categoria or not re.fullmatch(r"\d{4}-\d{2}", mes):
        return jsonify({'ok': False, 'mensagem': 'Parâmetros inválidos.'}), 400
    with get_db_connection() as conn:
        valid = conn.execute("SELECT id FROM categorias WHERE id = ? AND (usuario_id = ? OR usuario_id IS NULL)", (id_categoria, uid)).fetchone()
        if not valid:
            return jsonify({'ok': False, 'mensagem': 'Categoria inválida.'}), 404
        existing = conn.execute(
            "SELECT id FROM orcamentos WHERE usuario_id=? AND ano_mes=? AND id_categoria=? AND id_subcategoria IS NULL",
            (uid, mes, id_categoria),
        ).fetchone()
        if existing:
            if valor <= 0:
                conn.execute('DELETE FROM orcamentos WHERE id=?', (existing['id'],))
            else:
                conn.execute('UPDATE orcamentos SET valor=? WHERE id=?', (valor, existing['id']))
        elif valor > 0:
            conn.execute(
                "INSERT INTO orcamentos (usuario_id, ano_mes, id_categoria, id_subcategoria, valor) VALUES (?, ?, ?, NULL, ?)",
                (uid, mes, id_categoria, valor),
            )
        conn.commit()
    return jsonify({'ok': True})
