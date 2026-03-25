from __future__ import annotations

import logging
_log = logging.getLogger(__name__)

from datetime import datetime, date, timedelta

import regex

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection, _ensure_user_config, ensure_defensive_schema_compatibility, registrar_fallback_schema
from settings import APP_VERSION
from common import _visao_where, _fetch_categorias_com_subs, _fetch_categorias_visiveis, _fetch_subcategorias_visiveis, _validar_categoria_subcategoria, gerar_recorrentes_do_mes
from services import _parse_centavos, _centavos_to_reais, _add_months, _apply_regras, _sugerir_categoria_por_historico, _safe_ymd, _normalizar_valor_por_categoria, _conta_id_from_meio, _ajustar_saldo_conta, _calcular_ano_mes_fatura
from services_v21_additions import sugerir_categoria_alta_confianca, sugerir_operacao_financeira, construir_meta_sugestao
from ai_services import categorizar_lote
from flow_utils import criar_recorrencia, dia_referencia_para_recorrencia, resumo_meio_pagamento
from financiamento import _ensure_table as _ensure_financiamentos_table, _upsert_patrimonio_financiamento, _label_status as _label_status_financiamento, _enrich as _enrich_financiamento
from consorcio import _ensure_table as _ensure_consorcios_table, _upsert_patrimonio_consorcio, _label_status as _label_status_consorcio, _enrich as _enrich_consorcio
from implantacao_snapshots import competencia_snapshot_cartao, fetch_snapshot_rows, snapshot_cols
from taxonomy import category_match_key, canonicalize_category_name, canonicalize_subcategory_name, subcategory_match_key

bp = Blueprint("config", __name__)


def _safe_int(value, default: int, *, min_value: int | None = None, max_value: int | None = None) -> int:
    try:
        result = int(str(value).strip())
    except (TypeError, ValueError):
        result = int(default)
    if min_value is not None:
        result = max(min_value, result)
    if max_value is not None:
        result = min(max_value, result)
    return result


def _table_cols(conn, table: str) -> set[str]:
    return snapshot_cols(conn, table, contexto='config')


def _compute_db_perf(conn) -> dict:
    perf = {"page_count": 0, "freelist_count": 0, "fragment_pct": 0, "wal_size_mb": 0.0}
    try:
        page_count = int((conn.execute("PRAGMA page_count").fetchone() or [0])[0] or 0)
        freelist = int((conn.execute("PRAGMA freelist_count").fetchone() or [0])[0] or 0)
        perf["page_count"] = page_count
        perf["freelist_count"] = freelist
        perf["fragment_pct"] = round((freelist / page_count) * 100, 1) if page_count > 0 else 0.0
    except Exception as e:
        _log.warning("[config] db_perf pragmas: %s", e)
    try:
        wal_mode = str((conn.execute("PRAGMA journal_mode").fetchone() or [""])[0] or "").lower()
        if wal_mode == 'wal':
            db_info = conn.execute("PRAGMA database_list").fetchone()
            db_path = db_info[2] if db_info and len(db_info) >= 3 else ""
            if db_path:
                from pathlib import Path as _Path
                wal_file = _Path(str(db_path) + '-wal')
                perf['wal_size_mb'] = round((wal_file.stat().st_size / (1024 * 1024)), 2) if wal_file.exists() else 0.0
    except Exception as e:
        _log.warning("[config] db_perf wal: %s", e)
    return perf


@bp.route("/configuracoes", methods=["GET", "POST"])
@login_required
def index():
    """Redireciona para a página de configurações principal.
    Mantido por compatibilidade com links antigos.
    """
    return redirect(url_for("config.config"), code=301)


@bp.route("/configuracoes/contas", methods=["GET", "POST"])
@login_required
def index_contas():
    """Página de configuração inicial de contas e cartões."""
    uid = int(current_user.id)
    with get_db_connection() as conn:
        if request.method == "POST":
            tipo = (request.form.get("tipo_form") or "").strip()

            if tipo == "conta":
                nome = (request.form.get("nome") or "").strip()
                if not nome:
                    flash("Informe o nome da conta.", "warning")
                    return redirect(url_for("config.index_contas"))

                # FIX UX-003: Prevenir contas duplicadas
                existe = conn.execute("SELECT id FROM contas WHERE lower(nome) = ? AND usuario_id = ?", (nome.lower(), uid)).fetchone()
                if existe:
                    flash(f"Você já possui uma conta chamada '{nome}'.", "warning")
                    return redirect(url_for("config.index_contas"))

                saldo_ini = _parse_centavos(request.form.get("saldo_inicial"))
                conn.execute(
                    "INSERT INTO contas (nome, saldo_inicial, saldo_atual, usuario_id) VALUES (?, ?, ?, ?)",
                    (nome, saldo_ini, saldo_ini, uid),
                )

            elif tipo == "cartao":
                nome_cartao = (request.form.get("nome_cartao") or "").strip()
                if not nome_cartao:
                    flash("Informe o nome do cartão.", "warning")
                    return redirect(url_for("config.index_contas"))

                # FIX UX-003: Prevenir cartões duplicados
                existe_cartao = conn.execute("SELECT id FROM cartoes WHERE lower(nome) = ? AND usuario_id = ?", (nome_cartao.lower(), uid)).fetchone()
                if existe_cartao:
                    flash(f"Você já possui um cartão chamado '{nome_cartao}'.", "warning")
                    return redirect(url_for("config.index_contas"))

                limite = _parse_centavos(request.form.get("limite"))

                try:
                    dia_fech = int(request.form.get("dia_fechamento") or 1)
                except Exception:
                    _log.warning('[config] Erro silencioso em: dia_fech = int(request.form.get(dia_fechamento) or')
                    dia_fech = 1
                try:
                    dia_venc = int(request.form.get("dia_vencimento") or 10)
                except Exception:
                    _log.warning('[config] Erro silencioso em: dia_venc = int(request.form.get(dia_vencimento) or')
                    dia_venc = 10

                # Evita valores fora do padrão (ciclos de cartão geralmente até 28 por causa de fevereiro)
                dia_fech = max(1, min(dia_fech, 28))
                dia_venc = max(1, min(dia_venc, 28))

                try:
                    id_conta = int(request.form.get("id_conta") or 0)
                except Exception:
                    _log.warning('[config] Erro silencioso em: id_conta = int(request.form.get(id_conta) or 0)')
                    id_conta = 0

                ok = conn.execute("SELECT id FROM contas WHERE id = ? AND usuario_id = ?", (id_conta, uid)).fetchone()
                if not ok:
                    flash("Conta inválida para vincular o cartão.", "warning")
                    return redirect(url_for("config.index_contas"))

                conn.execute(
                    "INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id) VALUES (?, ?, ?, ?, ?, ?)",
                    (nome_cartao, limite, dia_fech, dia_venc, id_conta, uid),
                )

            else:
                flash("Ação inválida.", "warning")
                return redirect(url_for("config.index_contas"))

            conn.commit()
            return redirect(url_for("config.index_contas"))
        
        contas = [dict(c) for c in conn.execute("SELECT * FROM contas WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()]
        for c in contas:
            c["saldo_inicial"] = _centavos_to_reais(c.get("saldo_inicial"), 0.0)
            c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)

        cartoes = [dict(c) for c in conn.execute("SELECT * FROM cartoes WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()]
        for ca in cartoes:
            ca["limite"] = _centavos_to_reais(ca.get("limite"), 0.0)

        return render_template("index.html", contas=contas, cartoes=cartoes)




def _ensure_implantacao_schema(conn) -> None:
    ensure_defensive_schema_compatibility(conn)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS implantacao_inicial (
            usuario_id INTEGER PRIMARY KEY,
            data_base TEXT,
            conta_principal_id INTEGER,
            etapa_contas_concluida INTEGER NOT NULL DEFAULT 0,
            etapa_cartoes_concluida INTEGER NOT NULL DEFAULT 0,
            etapa_recorrencias_concluida INTEGER NOT NULL DEFAULT 0,
            etapa_contratos_concluida INTEGER NOT NULL DEFAULT 0,
            etapa_patrimonio_concluida INTEGER NOT NULL DEFAULT 0,
            revisao_concluida INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS implantacao_contas_snapshot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            conta_id INTEGER NOT NULL,
            conta_nome TEXT NOT NULL,
            data_base TEXT NOT NULL,
            saldo_inicial INTEGER NOT NULL DEFAULT 0,
            saldo_disponivel INTEGER NOT NULL DEFAULT 0,
            is_principal INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(usuario_id, conta_id),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS implantacao_cartoes_snapshot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            cartao_id INTEGER NOT NULL,
            cartao_nome TEXT NOT NULL,
            conta_id INTEGER,
            conta_nome TEXT,
            data_base TEXT NOT NULL,
            mes_fatura_aberta TEXT,
            limite_total INTEGER NOT NULL DEFAULT 0,
            limite_utilizado INTEGER NOT NULL DEFAULT 0,
            fatura_aberta INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(usuario_id, cartao_id),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS implantacao_recorrentes_snapshot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            recorrente_id INTEGER NOT NULL,
            descricao TEXT NOT NULL,
            valor INTEGER NOT NULL DEFAULT 0,
            natureza TEXT,
            frequencia TEXT,
            proxima_execucao TEXT,
            meio_pagamento TEXT,
            meio_label TEXT,
            categoria_nome TEXT,
            subcategoria_nome TEXT,
            status_mes TEXT,
            data_base TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(usuario_id, recorrente_id),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS implantacao_financiamentos_snapshot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            financiamento_id INTEGER NOT NULL,
            nome TEXT NOT NULL,
            data_base TEXT NOT NULL,
            parcela_atual INTEGER NOT NULL DEFAULT 0,
            parcelas_total INTEGER NOT NULL DEFAULT 0,
            saldo_devedor_snapshot INTEGER NOT NULL DEFAULT 0,
            status TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(usuario_id, financiamento_id),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS implantacao_consorcios_snapshot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            consorcio_id INTEGER NOT NULL,
            nome TEXT NOT NULL,
            data_base TEXT NOT NULL,
            parcela_atual INTEGER NOT NULL DEFAULT 0,
            total_parcelas INTEGER NOT NULL DEFAULT 0,
            valor_credito INTEGER NOT NULL DEFAULT 0,
            contemplado INTEGER NOT NULL DEFAULT 0,
            status TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(usuario_id, consorcio_id),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS implantacao_dividas_snapshot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            patrimonio_id INTEGER NOT NULL,
            descricao TEXT NOT NULL,
            instituicao TEXT,
            saldo_devedor INTEGER NOT NULL DEFAULT 0,
            status TEXT,
            data_base TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(usuario_id, patrimonio_id),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS implantacao_patrimonio_snapshot (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id INTEGER NOT NULL,
            patrimonio_id INTEGER NOT NULL,
            tipo TEXT NOT NULL,
            descricao TEXT NOT NULL,
            instituicao TEXT,
            valor_referencia INTEGER NOT NULL DEFAULT 0,
            acumulado INTEGER NOT NULL DEFAULT 0,
            classe_investimento TEXT,
            prazo_projeto TEXT,
            ano_alvo INTEGER,
            data_base TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(usuario_id, patrimonio_id),
            FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
        )
    """)
    missing_impl_cols = {
        "implantacao_contas_snapshot": {
            "conta_nome": "TEXT",
            "data_base": "TEXT",
            "saldo_inicial": "INTEGER NOT NULL DEFAULT 0",
            "saldo_disponivel": "INTEGER NOT NULL DEFAULT 0",
            "is_principal": "INTEGER NOT NULL DEFAULT 0",
            "created_at": "TEXT",
        },
        "implantacao_cartoes_snapshot": {
            "cartao_nome": "TEXT",
            "conta_nome": "TEXT",
            "data_base": "TEXT",
            "mes_fatura_aberta": "TEXT",
            "limite_total": "INTEGER NOT NULL DEFAULT 0",
            "limite_utilizado": "INTEGER NOT NULL DEFAULT 0",
            "fatura_aberta": "INTEGER NOT NULL DEFAULT 0",
            "created_at": "TEXT",
        },
    }
    for table, cols in missing_impl_cols.items():
        existing = _table_cols(conn, table)
        for col, col_sql in cols.items():
            if col not in existing:
                try:
                    # BUG-021 FIX: validar identificadores antes de ALTER TABLE
                    from database import _validar_identificador
                    if not (_validar_identificador(table) and _validar_identificador(col)):
                        _log.warning("[config] Identificador inválido rejeitado: %s.%s", table, col)
                        continue
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_sql}")
                except Exception as e:
                    _log.warning("[config] migrate %s.%s: %s", table, col, e)

    for idx_sql in [
        "CREATE INDEX IF NOT EXISTS idx_impl_contas_uid ON implantacao_contas_snapshot(usuario_id)",
        "CREATE INDEX IF NOT EXISTS idx_impl_cartoes_uid ON implantacao_cartoes_snapshot(usuario_id)",
        "CREATE INDEX IF NOT EXISTS idx_impl_rec_uid ON implantacao_recorrentes_snapshot(usuario_id)",
        "CREATE INDEX IF NOT EXISTS idx_impl_fin_uid ON implantacao_financiamentos_snapshot(usuario_id)",
        "CREATE INDEX IF NOT EXISTS idx_impl_con_uid ON implantacao_consorcios_snapshot(usuario_id)",
        "CREATE INDEX IF NOT EXISTS idx_impl_div_uid ON implantacao_dividas_snapshot(usuario_id)",
        "CREATE INDEX IF NOT EXISTS idx_impl_pat_uid ON implantacao_patrimonio_snapshot(usuario_id)",
    ]:
        conn.execute(idx_sql)


def _upsert_implantacao_base(conn, uid: int) -> dict:
    _ensure_implantacao_schema(conn)
    row = conn.execute("SELECT * FROM implantacao_inicial WHERE usuario_id = ?", (uid,)).fetchone()
    if not row:
        conn.execute("INSERT INTO implantacao_inicial (usuario_id, data_base) VALUES (?, ?)", (uid, date.today().isoformat()))
        row = conn.execute("SELECT * FROM implantacao_inicial WHERE usuario_id = ?", (uid,)).fetchone()
    return dict(row)


def _competencia_snapshot_cartao(snapshot: dict | None, *, data_base: str | None = None, dia_fechamento: int | None = None, dia_vencimento: int | None = None) -> str:
    return competencia_snapshot_cartao(
        snapshot,
        data_base=data_base,
        dia_fechamento=dia_fechamento,
        dia_vencimento=dia_vencimento,
        contexto='config:implantacao_cartoes_snapshot',
    ) or ((data_base or date.today().isoformat())[:7])


def _resetar_execucoes_recorrente_mes(conn, uid: int, recorrente_id: int, competencia: str) -> None:
    rows = conn.execute(
        "SELECT e.id AS exec_id, l.id AS lanc_id, l.valor, l.meio_pagamento, l.realizado FROM recorrentes_execucoes e JOIN lancamentos l ON l.id = e.lancamento_id WHERE e.recorrente_id = ? AND e.usuario_id = ? AND substr(e.ano_mes,1,7) = ?",
        (recorrente_id, uid, competencia),
    ).fetchall()
    for row in rows:
        try:
            meio = str(row['meio_pagamento'] or '')
            if meio.startswith('conta_') and str(row['realizado'] or 'NAO').upper() == 'SIM':
                conta_id = _conta_id_from_meio(meio)
                if conta_id:
                    _ajustar_saldo_conta(conn, conta_id, -int(row['valor'] or 0), uid)
        except Exception as e:
            _log.warning('[implantacao] reset recorrencia saldo uid=%s rec=%s: %s', uid, recorrente_id, e)
        conn.execute("DELETE FROM recorrentes_execucoes WHERE id = ?", (int(row['exec_id']),))
        conn.execute("DELETE FROM lancamentos WHERE id = ? AND usuario_id = ?", (int(row['lanc_id']), uid))


def _garantir_lancamento_contrato_mes(conn, uid: int, *, tipo: str, contrato_id: int, competencia: str, descricao: str, valor_centavos: int, data_base: str, meio: str, id_categoria: int | None) -> None:
    valor_centavos = abs(int(valor_centavos or 0))
    if valor_centavos <= 0:
        return
    tag = f'implantacao-{tipo}:{contrato_id}:{competencia}'
    try:
        dia = int((_safe_ymd(data_base) or date.today().isoformat())[8:10])
    except Exception:
        dia = 10
    y, m = (int(x) for x in competencia.split('-'))
    import calendar as _cal
    data_comp = f"{y:04d}-{m:02d}-{max(1, min(dia, _cal.monthrange(y, m)[1])):02d}"

    # BUG-005 FIX: quando o meio é cartão, o vencimento e ano_mes_fatura devem ser
    # derivados do dia_vencimento real do cartão, não da data_competencia.
    vencimento = data_comp
    ano_mes_fatura_cartao = None
    if meio.startswith("cartao_"):
        try:
            from common import _card_cycle_info
            from services import _calcular_ano_mes_fatura as _amf
            cartao_id_bug5 = int(meio.split("_")[1])
            c = conn.execute("SELECT dia_fechamento, dia_vencimento FROM cartoes WHERE id = ?", (cartao_id_bug5,)).fetchone()
            if c:
                dia_fech = int(c["dia_fechamento"] or 1)
                dia_venc = int(c["dia_vencimento"] or 10)
                ano_mes_fatura_cartao = _amf(data_comp, dia_fech, dia_venc)
                _cycle = _card_cycle_info(ano_mes_fatura_cartao, dia_fech, dia_venc)
                vencimento = _cycle["data_vencimento"]
        except Exception as _ev:
            _log.warning("[garantir_contrato_mes] vencimento cartao fallback: %s", _ev)

    row = conn.execute(
        "SELECT id FROM lancamentos WHERE usuario_id = ? AND tags LIKE ? AND substr(COALESCE(ano_mes_ciclo, ano_mes_fatura, data_competencia),1,7) = ? ORDER BY id DESC LIMIT 1",
        (uid, f'%{tag}%', competencia),
    ).fetchone()
    if row:
        conn.execute(
            "UPDATE lancamentos SET valor = ?, descricao = ?, id_categoria = ?, meio_pagamento = ?, data_competencia = ?, vencimento = ?, ano_mes_ciclo = ?, ano_mes_fatura = ?, tags = ? WHERE id = ? AND usuario_id = ?",
            (-valor_centavos, descricao, id_categoria, meio, data_comp, vencimento, competencia, ano_mes_fatura_cartao, tag, int(row['id']), uid),
        )
        return
    conn.execute(
        "INSERT INTO lancamentos (valor, descricao, data_competencia, vencimento, id_categoria, meio_pagamento, ano_mes_ciclo, ano_mes_fatura, usuario_id, realizado, tags) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (-valor_centavos, descricao, data_comp, vencimento, id_categoria, meio, competencia, ano_mes_fatura_cartao, uid, 'NAO', tag),
    )


def _remover_lancamento_contrato_mes(conn, uid: int, *, tipo: str, contrato_id: int, competencia: str) -> None:
    tag = f'implantacao-{tipo}:{contrato_id}:{competencia}'
    conn.execute(
        "DELETE FROM lancamentos WHERE usuario_id = ? AND tags LIKE ? AND substr(COALESCE(ano_mes_ciclo, ano_mes_fatura, data_competencia),1,7) = ?",
        (uid, f'%{tag}%', competencia),
    )


def _definir_pagamento_lancamento_implantacao(conn, uid: int, *, tipo: str, contrato_id: int, competencia: str, pago: bool) -> None:
    tag = f'implantacao-{tipo}:{contrato_id}:{competencia}'
    if pago:
        conn.execute(
            "UPDATE lancamentos SET realizado='SIM', data_pagamento=COALESCE(data_pagamento, COALESCE(vencimento, data_competencia)) WHERE usuario_id = ? AND tags LIKE ? AND substr(COALESCE(ano_mes_ciclo, ano_mes_fatura, data_competencia),1,7) = ?",
            (uid, f'%{tag}%', competencia),
        )
        return
    conn.execute(
        "UPDATE lancamentos SET realizado='NAO', data_pagamento=NULL WHERE usuario_id = ? AND tags LIKE ? AND substr(COALESCE(ano_mes_ciclo, ano_mes_fatura, data_competencia),1,7) = ?",
        (uid, f'%{tag}%', competencia),
    )


def _status_obrigacao_contrato_mes(conn, uid: int, *, tipo: str, contrato_id: int, competencia: str) -> tuple[str, str]:
    tag = f'implantacao-{tipo}:{contrato_id}:{competencia}'
    row = conn.execute(
        "SELECT realizado FROM lancamentos WHERE usuario_id = ? AND tags LIKE ? AND substr(COALESCE(ano_mes_ciclo, ano_mes_fatura, data_competencia),1,7) = ? ORDER BY id DESC LIMIT 1",
        (uid, f'%{tag}%', competencia),
    ).fetchone()
    if not row:
        return 'sem_obrigacao', 'Obrigação do mês ainda não refletida'
    if str(row['realizado'] or 'NAO').upper() == 'SIM':
        return 'obrigacao_paga', 'Obrigação do mês já baixada'
    return 'obrigacao_pendente', 'Obrigação do mês gerada e pendente'


def _proxima_execucao_implantacao(data_base: str, frequencia: str, dia_vencimento: int, dia_semana: int | None = None, mes_vencimento: int | None = None) -> str | None:
    try:
        base = datetime.strptime((_safe_ymd(data_base) or date.today().isoformat())[:10], "%Y-%m-%d").date()
        freq = (frequencia or 'mensal').strip().lower()
        if freq == 'semanal':
            alvo = int(dia_semana or 0)
            delta = (alvo - base.weekday()) % 7
            return (base if delta == 0 else base + timedelta(days=delta)).isoformat()
        if freq == 'anual':
            mv = max(1, min(int(mes_vencimento or base.month), 12))
            ano = base.year
            dmax = __import__('calendar').monthrange(ano, mv)[1]
            prox = date(ano, mv, min(max(1, int(dia_vencimento or 1)), dmax))
            if prox < base:
                ano += 1
                dmax = __import__('calendar').monthrange(ano, mv)[1]
                prox = date(ano, mv, min(max(1, int(dia_vencimento or 1)), dmax))
            return prox.isoformat()
        dmax = __import__('calendar').monthrange(base.year, base.month)[1]
        prox = date(base.year, base.month, min(max(1, int(dia_vencimento or 1)), dmax))
        if prox < base:
            if base.month == 12:
                ano, mes = base.year + 1, 1
            else:
                ano, mes = base.year, base.month + 1
            dmax = __import__('calendar').monthrange(ano, mes)[1]
            prox = date(ano, mes, min(max(1, int(dia_vencimento or 1)), dmax))
        return prox.isoformat()
    except Exception:
        return None


def _tipo_label_patrimonio(tipo: str | None) -> str:
    mapa = {
        'bem': 'Bem',
        'investimento': 'Investimento',
        'reserva': 'Reserva',
        'projeto': 'Projeto',
        'divida': 'Dívida',
    }
    return mapa.get(str(tipo or '').lower(), 'Patrimônio')


def _prestacao_implantacao_segura_cent(
    info: dict | None,
    *,
    saldo_devedor_cent: int = 0,
    pv_cent: int = 0,
    parcelas_pagas: int = 0,
    prazo: int = 0,
) -> int:
    """Retorna o valor da prestação em centavos com fallback seguro.

    Usa ``prestacao_atual`` do enrich quando disponível e plausível.
    Se o valor for zero ou suspeito (> 3× o saldo base / parcelas restantes),
    cai para o cálculo simples saldo ÷ restantes.
    """
    d = info or {}
    prest_cent = int(round(float(d.get('prestacao_atual') or 0.0) * 100))
    base_cent = max(int(saldo_devedor_cent or 0), int(pv_cent or 0))
    restantes = max(1, int(prazo or 0) - int(parcelas_pagas or 0))
    fallback_cent = max(1, int(round(base_cent / restantes))) if base_cent > 0 else 0
    if prest_cent <= 0:
        return fallback_cent
    if base_cent > 0 and prest_cent > base_cent * 3:
        _log.warning(
            '[implantacao] prestacao suspeita — usando fallback. '
            'prest=%s base=%s prazo=%s pagas=%s',
            prest_cent, base_cent, prazo, parcelas_pagas,
        )
        return fallback_cent or prest_cent
    return prest_cent


def _status_implantacao_recorrente_mes(conn, uid: int, recorrente_id: int, competencia: str) -> tuple[str, str]:
    try:
        row = conn.execute(
            "SELECT l.realizado, l.id FROM recorrentes_execucoes e JOIN lancamentos l ON l.id = e.lancamento_id WHERE e.recorrente_id = ? AND e.usuario_id = ? AND substr(e.ano_mes,1,7) = ? ORDER BY e.id DESC LIMIT 1",
            (recorrente_id, uid, competencia),
        ).fetchone()
        if not row:
            return 'nao_gerado', 'Ainda não gerada no mês'
        if str(row['realizado'] or 'SIM').upper() == 'SIM':
            return 'pago', 'Gerada e baixada no mês'
        return 'pendente', 'Gerada e pendente no mês'
    except Exception:
        return 'erro', 'Não foi possível validar o reflexo'


def _status_implantacao_financiamento(conn, uid: int, financiamento_id: int, snapshot_saldo: int, competencia: str) -> tuple[str, str, float]:
    try:
        row = conn.execute("SELECT * FROM financiamentos WHERE id = ? AND usuario_id = ?", (financiamento_id, uid)).fetchone()
        if not row:
            return 'ausente', 'Financiamento não encontrado no módulo operacional', 0.0
        info = _enrich_financiamento(row)
        saldo_atual = float(info.get('saldo_devedor') or 0.0)
        delta = round((_centavos_to_reais(snapshot_saldo, 0.0) - saldo_atual), 2)
        obrig_key, obrig_label = _status_obrigacao_contrato_mes(conn, uid, tipo='financiamento', contrato_id=financiamento_id, competencia=competencia)
        if delta > 0:
            return 'evoluiu', f'Saldo devedor já reduziu desde a implantação • {obrig_label}', delta
        if delta < 0:
            return 'divergente', f'Saldo atual ficou maior que o snapshot inicial • {obrig_label}', delta
        return ('alinhado' if obrig_key != 'sem_obrigacao' else 'alerta'), f'Saldo operacional alinhado ao snapshot • {obrig_label}', delta
    except Exception:
        return 'erro', 'Não foi possível validar o financiamento', 0.0


def _status_implantacao_consorcio(conn, uid: int, consorcio_id: int, parcela_snapshot: int, competencia: str) -> tuple[str, str, int]:
    try:
        row = conn.execute("SELECT * FROM consorcios WHERE id = ? AND usuario_id = ?", (consorcio_id, uid)).fetchone()
        if not row:
            return 'ausente', 'Consórcio não encontrado no módulo operacional', 0
        info = _enrich_consorcio(row)
        parcela_atual = int(info.get('parcela_atual') or 0)
        delta = parcela_atual - int(parcela_snapshot or 0)
        obrig_key, obrig_label = _status_obrigacao_contrato_mes(conn, uid, tipo='consorcio', contrato_id=consorcio_id, competencia=competencia)
        if delta > 0:
            return 'evoluiu', f'Parcela atual avançou desde a implantação • {obrig_label}', delta
        if delta < 0:
            return 'divergente', f'Parcela atual ficou menor que a implantada • {obrig_label}', delta
        return ('alinhado' if obrig_key != 'sem_obrigacao' else 'alerta'), f'Parcela atual alinhada ao snapshot • {obrig_label}', delta
    except Exception:
        return 'erro', 'Não foi possível validar o consórcio', 0


@bp.route("/implantacao-inicial", methods=["GET", "POST"])
@login_required
def implantacao_inicial():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _ensure_implantacao_schema(conn)
        _ensure_financiamentos_table(conn)
        _ensure_consorcios_table(conn)
        patrimonio_cols = _table_cols(conn, 'patrimonio')
        resumo_base = _upsert_implantacao_base(conn, uid)
        data_base_atual = _safe_ymd(resumo_base.get('data_base')) or date.today().isoformat()
        if request.method == 'POST':
            acao = (request.form.get('acao') or '').strip()
            data_base = _safe_ymd(request.form.get('data_base') or data_base_atual) or date.today().isoformat()
            if acao == 'salvar_data_base':
                conn.execute("UPDATE implantacao_inicial SET data_base=?, updated_at=datetime('now') WHERE usuario_id=?", (data_base, uid))
                flash('Data-base da implantação salva.', 'success')
            elif acao == 'salvar_conta_inicial':
                conta_id = _safe_int(request.form.get('conta_id') or 0, 0)
                nome_nova = (request.form.get('nome_nova_conta') or '').strip()
                saldo = _parse_centavos(request.form.get('saldo_atual'))
                if conta_id > 0:
                    row = conn.execute("SELECT id, nome FROM contas WHERE id=? AND usuario_id=?", (conta_id, uid)).fetchone()
                    if not row:
                        flash('Conta selecionada é inválida.', 'warning')
                        return redirect(url_for('config.implantacao_inicial'))
                    conta_id = int(row['id'])
                    conta_nome = row['nome']
                    conn.execute("UPDATE contas SET saldo_inicial=?, saldo_atual=? WHERE id=? AND usuario_id=?", (saldo, saldo, conta_id, uid))
                else:
                    if not nome_nova:
                        flash('Informe a conta existente ou o nome de uma nova conta.', 'warning')
                        return redirect(url_for('config.implantacao_inicial'))
                    cur = conn.execute("INSERT INTO contas (nome, saldo_inicial, saldo_atual, usuario_id) VALUES (?, ?, ?, ?)", (nome_nova, saldo, saldo, uid))
                    conta_id = int(cur.lastrowid)
                    conta_nome = nome_nova
                is_principal = 1 if request.form.get('conta_principal') == '1' or request.form.get('conta_principal') == 'on' else 0
                conn.execute(
                    "INSERT INTO implantacao_contas_snapshot (usuario_id, conta_id, conta_nome, data_base, saldo_inicial, saldo_disponivel, is_principal) VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(usuario_id, conta_id) DO UPDATE SET conta_nome=excluded.conta_nome, data_base=excluded.data_base, saldo_inicial=excluded.saldo_inicial, saldo_disponivel=excluded.saldo_disponivel, is_principal=excluded.is_principal, created_at=datetime('now')",
                    (uid, conta_id, conta_nome, data_base, saldo, saldo, is_principal),
                )
                if is_principal:
                    conn.execute("UPDATE implantacao_contas_snapshot SET is_principal=CASE WHEN conta_id=? THEN 1 ELSE 0 END WHERE usuario_id=?", (conta_id, uid))
                    conn.execute("UPDATE implantacao_inicial SET conta_principal_id=?, etapa_contas_concluida=1, updated_at=datetime('now') WHERE usuario_id=?", (conta_id, uid))
                else:
                    conn.execute("UPDATE implantacao_inicial SET etapa_contas_concluida=1, updated_at=datetime('now') WHERE usuario_id=?", (uid,))
                flash('Conta sincronizada na implantação.', 'success')
            elif acao == 'salvar_cartao_inicial':
                cartao_id = _safe_int(request.form.get('cartao_id') or 0, 0)
                nome_cartao = (request.form.get('nome_novo_cartao') or '').strip()
                id_conta = _safe_int(request.form.get('id_conta_pagamento') or 0, 0)
                if id_conta <= 0:
                    flash('Selecione a conta de pagamento da fatura.', 'warning')
                    return redirect(url_for('config.implantacao_inicial'))
                conta = conn.execute("SELECT id, nome FROM contas WHERE id=? AND usuario_id=?", (id_conta, uid)).fetchone()
                if not conta:
                    flash('Conta de pagamento inválida.', 'warning')
                    return redirect(url_for('config.implantacao_inicial'))
                limite_total = max(0, _parse_centavos(request.form.get('limite_total')))
                limite_utilizado = max(0, _parse_centavos(request.form.get('limite_utilizado')))
                fatura_aberta = max(0, _parse_centavos(request.form.get('fatura_aberta')))
                dia_fechamento = _safe_int(request.form.get('dia_fechamento') or 1, 1, min_value=1, max_value=28)
                dia_vencimento = _safe_int(request.form.get('dia_vencimento') or 10, 10, min_value=1, max_value=28)
                mes_fatura_aberta = _competencia_snapshot_cartao({'mes_fatura_aberta': request.form.get('mes_fatura_aberta'), 'data_base': data_base}, data_base=data_base, dia_fechamento=dia_fechamento, dia_vencimento=dia_vencimento)
                if cartao_id > 0:
                    row = conn.execute("SELECT id, nome FROM cartoes WHERE id=? AND usuario_id=?", (cartao_id, uid)).fetchone()
                    if not row:
                        flash('Cartão selecionado é inválido.', 'warning')
                        return redirect(url_for('config.implantacao_inicial'))
                    cartao_id = int(row['id'])
                    cartao_nome = row['nome']
                    conn.execute("UPDATE cartoes SET limite=?, dia_fechamento=?, dia_vencimento=?, id_conta=? WHERE id=? AND usuario_id=?", (limite_total, dia_fechamento, dia_vencimento, id_conta, cartao_id, uid))
                else:
                    if not nome_cartao:
                        flash('Informe o cartão existente ou o nome de um novo cartão.', 'warning')
                        return redirect(url_for('config.implantacao_inicial'))
                    cur = conn.execute("INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id) VALUES (?, ?, ?, ?, ?, ?)", (nome_cartao, limite_total, dia_fechamento, dia_vencimento, id_conta, uid))
                    cartao_id = int(cur.lastrowid)
                    cartao_nome = nome_cartao
                conn.execute(
                    "INSERT INTO implantacao_cartoes_snapshot (usuario_id, cartao_id, cartao_nome, conta_id, conta_nome, data_base, mes_fatura_aberta, limite_total, limite_utilizado, fatura_aberta) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(usuario_id, cartao_id) DO UPDATE SET cartao_nome=excluded.cartao_nome, conta_id=excluded.conta_id, conta_nome=excluded.conta_nome, data_base=excluded.data_base, mes_fatura_aberta=excluded.mes_fatura_aberta, limite_total=excluded.limite_total, limite_utilizado=excluded.limite_utilizado, fatura_aberta=excluded.fatura_aberta, created_at=datetime('now')",
                    (uid, cartao_id, cartao_nome, id_conta, conta['nome'], data_base, mes_fatura_aberta, limite_total, limite_utilizado, fatura_aberta),
                )
                conn.execute("UPDATE implantacao_inicial SET etapa_cartoes_concluida=1, updated_at=datetime('now') WHERE usuario_id=?", (uid,))
                flash('Cartão sincronizado na implantação.', 'success')
            elif acao == 'salvar_recorrente_inicial':
                recorrente_id = _safe_int(request.form.get('recorrente_id') or 0, 0)
                descricao = (request.form.get('descricao_recorrente') or '').strip()
                id_categoria, id_subcategoria = _validar_categoria_subcategoria(conn, uid, request.form.get('id_categoria'), request.form.get('id_subcategoria'))
                valor = _normalizar_valor_por_categoria(conn, id_categoria, _parse_centavos(request.form.get('valor_recorrente')))
                if not descricao and recorrente_id <= 0:
                    flash('Informe a descrição da recorrência.', 'warning')
                    return redirect(url_for('config.implantacao_inicial'))
                meio = (request.form.get('meio_pagamento_recorrente') or '').strip()
                if not meio:
                    flash('Selecione a origem financeira da recorrência.', 'warning')
                    return redirect(url_for('config.implantacao_inicial'))
                frequencia = (request.form.get('frequencia') or 'mensal').strip().lower()
                status_mes = (request.form.get('status_mes') or 'pendente').strip().lower()
                competencia = (request.form.get('competencia_ym') or data_base[:7]).strip()[:7]
                dia_vencimento = _safe_int(request.form.get('dia_vencimento_recorrente') or 1, 1, min_value=1, max_value=31)
                dia_semana = request.form.get('dia_semana')
                mes_vencimento = request.form.get('mes_vencimento')
                debito_automatico = 1 if request.form.get('debito_automatico') else 0
                if recorrente_id > 0:
                    row = conn.execute("SELECT id, descricao FROM recorrentes WHERE id=? AND usuario_id=?", (recorrente_id, uid)).fetchone()
                    if not row:
                        flash('Recorrência selecionada é inválida.', 'warning')
                        return redirect(url_for('config.implantacao_inicial'))
                    recorrente_id = int(row['id'])
                    descricao_final = descricao or row['descricao']
                    ativo = 0 if status_mes == 'pausado' else 1
                    conn.execute(
                        "UPDATE recorrentes SET descricao=?, valor=?, id_categoria=?, id_subcategoria=?, meio_pagamento=?, dia_vencimento=?, debito_automatico=?, frequencia=?, dia_semana=?, mes_vencimento=?, ativo=? WHERE id=? AND usuario_id=?",
                        (descricao_final, valor, id_categoria, id_subcategoria, meio, dia_vencimento, debito_automatico, frequencia, _safe_int(dia_semana, 0) if dia_semana not in (None, '') else None, _safe_int(mes_vencimento, 0) if mes_vencimento not in (None, '') else None, ativo, recorrente_id, uid),
                    )
                else:
                    recorrente_id = criar_recorrencia(conn, uid, descricao, valor, id_categoria, id_subcategoria, meio, dia_vencimento, frequencia=frequencia, debito_automatico=debito_automatico, dia_semana=_safe_int(dia_semana, 0) if dia_semana not in (None, '') else None, mes_vencimento=_safe_int(mes_vencimento, 0) if mes_vencimento not in (None, '') else None)
                    descricao_final = descricao
                    if status_mes == 'pausado':
                        conn.execute("UPDATE recorrentes SET ativo=0 WHERE id=? AND usuario_id=?", (recorrente_id, uid))
                _resetar_execucoes_recorrente_mes(conn, uid, recorrente_id, competencia)
                try:
                    gerar_recorrentes_do_mes(conn, uid, competencia)
                except Exception as e:
                    _log.warning('[implantacao] gerar recorrentes %s/%s: %s', uid, recorrente_id, e)
                if status_mes == 'pago':
                    lancs = conn.execute(
                        "SELECT l.id FROM lancamentos l JOIN recorrentes_execucoes e ON e.lancamento_id=l.id WHERE e.recorrente_id=? AND e.usuario_id=? AND (e.ano_mes=? OR e.ano_mes LIKE ?) ORDER BY l.id DESC",
                        (recorrente_id, uid, competencia, f'{competencia}%'),
                    ).fetchall()
                    for l in lancs:
                        conn.execute("UPDATE lancamentos SET realizado='SIM', data_pagamento=COALESCE(data_pagamento, COALESCE(vencimento, data_competencia)) WHERE id=? AND usuario_id=?", (int(l['id']), uid))
                elif status_mes == 'pausado':
                    lancs = conn.execute(
                        "SELECT l.id, e.id AS exec_id FROM lancamentos l JOIN recorrentes_execucoes e ON e.lancamento_id=l.id WHERE e.recorrente_id=? AND e.usuario_id=? AND (e.ano_mes=? OR e.ano_mes LIKE ?)",
                        (recorrente_id, uid, competencia, f'{competencia}%'),
                    ).fetchall()
                    for l in lancs:
                        conn.execute("DELETE FROM recorrentes_execucoes WHERE id=?", (int(l['exec_id']),))
                        conn.execute("DELETE FROM lancamentos WHERE id=? AND usuario_id=?", (int(l['id']), uid))
                cat_nome = None
                sub_nome = None
                if id_categoria:
                    row_cat = conn.execute("SELECT nome FROM categorias WHERE id=?", (id_categoria,)).fetchone()
                    cat_nome = row_cat['nome'] if row_cat else None
                if id_subcategoria:
                    row_sub = conn.execute("SELECT nome FROM subcategorias WHERE id=?", (id_subcategoria,)).fetchone()
                    sub_nome = row_sub['nome'] if row_sub else None
                meio_tipo, meio_nome = resumo_meio_pagamento(conn, meio)
                proxima = _proxima_execucao_implantacao(data_base, frequencia, dia_vencimento, _safe_int(dia_semana, 0) if dia_semana not in (None, '') else None, _safe_int(mes_vencimento, 0) if mes_vencimento not in (None, '') else None)
                natureza = 'Entrada' if valor > 0 else 'Saída'
                conn.execute(
                    "INSERT INTO implantacao_recorrentes_snapshot (usuario_id, recorrente_id, descricao, valor, natureza, frequencia, proxima_execucao, meio_pagamento, meio_label, categoria_nome, subcategoria_nome, status_mes, data_base) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(usuario_id, recorrente_id) DO UPDATE SET descricao=excluded.descricao, valor=excluded.valor, natureza=excluded.natureza, frequencia=excluded.frequencia, proxima_execucao=excluded.proxima_execucao, meio_pagamento=excluded.meio_pagamento, meio_label=excluded.meio_label, categoria_nome=excluded.categoria_nome, subcategoria_nome=excluded.subcategoria_nome, status_mes=excluded.status_mes, data_base=excluded.data_base, created_at=datetime('now')",
                    (uid, recorrente_id, descricao_final, valor, natureza, frequencia, proxima, meio, f'{meio_tipo} — {meio_nome}', cat_nome, sub_nome, status_mes, data_base),
                )
                conn.execute("UPDATE implantacao_inicial SET etapa_recorrencias_concluida=1, updated_at=datetime('now') WHERE usuario_id=?", (uid,))
                flash('Recorrência sincronizada na implantação.', 'success')
            elif acao == 'salvar_financiamento_inicial':
                financiamento_id = _safe_int(request.form.get('financiamento_id') or 0, 0)
                nome = (request.form.get('nome_financiamento') or '').strip()
                if not nome and financiamento_id <= 0:
                    flash('Informe a descrição do financiamento.', 'warning')
                    return redirect(url_for('config.implantacao_inicial'))
                valor_total = max(0, _parse_centavos(request.form.get('valor_total_financiamento')))
                valor_entrada = max(0, _parse_centavos(request.form.get('valor_entrada_financiamento')))
                saldo_devedor = max(0, _parse_centavos(request.form.get('saldo_devedor_financiamento')))
                taxa_mes = float((request.form.get('taxa_juros_mes') or '0').replace(',', '.')) if (request.form.get('taxa_juros_mes') or '').strip() else 0.0
                prazo = _safe_int(request.form.get('prazo_meses_financiamento') or 12, 12, min_value=1)
                parcelas_pagas = _safe_int(request.form.get('parcelas_pagas_financiamento') or 0, 0, min_value=0)
                sistema = (request.form.get('sistema_financiamento') or 'PRICE').strip().upper()
                status = (request.form.get('status_financiamento') or 'EM_ANDAMENTO').strip().upper()
                data_inicio = _safe_ymd(request.form.get('data_inicio_financiamento') or data_base) or data_base
                id_conta = _safe_int(request.form.get('id_conta_financiamento') or 0, 0)
                id_categoria = _safe_int(request.form.get('id_categoria_financiamento') or 0, 0) or None
                status_mes_fin = (request.form.get('status_mes_financiamento') or 'pendente').strip().lower()
                if status_mes_fin not in {'pendente', 'pago'}:
                    status_mes_fin = 'pendente'
                pv = max(0, valor_total - valor_entrada) or saldo_devedor
                if financiamento_id > 0:
                    row = conn.execute("SELECT id, nome, id_patrimonio_bem, id_patrimonio_divida FROM financiamentos WHERE id=? AND usuario_id=?", (financiamento_id, uid)).fetchone()
                    if not row:
                        flash('Financiamento selecionado é inválido.', 'warning')
                        return redirect(url_for('config.implantacao_inicial'))
                    bem_id = row['id_patrimonio_bem'] if 'id_patrimonio_bem' in row.keys() else None
                    divida_id = row['id_patrimonio_divida'] if 'id_patrimonio_divida' in row.keys() else None
                    conn.execute("UPDATE financiamentos SET nome=?, pv=?, valor_total=?, valor_entrada=?, taxa_mes=?, prazo=?, sistema=?, data_inicio=?, id_categoria=?, id_conta=?, parcelas_pagas=?, status=?, ativo=? WHERE id=? AND usuario_id=?", (nome or row['nome'], pv, valor_total, valor_entrada, taxa_mes, prazo, sistema, data_inicio, id_categoria, id_conta or None, parcelas_pagas, status, 0 if status == 'PAUSADO' else 1, financiamento_id, uid))
                else:
                    cur = conn.execute("INSERT INTO financiamentos (usuario_id, nome, pv, valor_total, valor_entrada, taxa_mes, prazo, sistema, data_inicio, id_categoria, id_conta, parcelas_pagas, ativo, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (uid, nome, pv, valor_total, valor_entrada, taxa_mes, prazo, sistema, data_inicio, id_categoria, id_conta or None, parcelas_pagas, 0 if status == 'PAUSADO' else 1, status))
                    financiamento_id = int(cur.lastrowid)
                    bem_id = None
                    divida_id = None
                bem_id, divida_id = _upsert_patrimonio_financiamento(conn, uid, nome, valor_total, saldo_devedor, bem_id, divida_id)
                conn.execute("UPDATE financiamentos SET id_patrimonio_bem=?, id_patrimonio_divida=? WHERE id=? AND usuario_id=?", (bem_id, divida_id, financiamento_id, uid))
                conn.execute(
                    "INSERT INTO implantacao_financiamentos_snapshot (usuario_id, financiamento_id, nome, data_base, parcela_atual, parcelas_total, saldo_devedor_snapshot, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(usuario_id, financiamento_id) DO UPDATE SET nome=excluded.nome, data_base=excluded.data_base, parcela_atual=excluded.parcela_atual, parcelas_total=excluded.parcelas_total, saldo_devedor_snapshot=excluded.saldo_devedor_snapshot, status=excluded.status, created_at=datetime('now')",
                    (uid, financiamento_id, nome, data_base, parcelas_pagas, prazo, saldo_devedor, status),
                )
                # BUG-FIX: Definir competencia para o bloco de financiamento (variável não era inicializada aqui)
                competencia = (request.form.get('competencia_ym') or data_base[:7]).strip()[:7]
                # PATCH: Definir competencia para o bloco de financiamento (UnboundLocalError em produção)
                competencia = (request.form.get('competencia_ym') or data_base[:7]).strip()[:7]
                # PATCH-v3: Definir competencia (UnboundLocalError em produção)
                competencia = (request.form.get('competencia_ym') or data_base[:7]).strip()[:7]
                try:
                    fin_row = conn.execute("SELECT * FROM financiamentos WHERE id=? AND usuario_id=?", (financiamento_id, uid)).fetchone()
                    fin_info = _enrich_financiamento(fin_row) if fin_row else {}
                    prest_cent = int(round(float(fin_info.get('prestacao_atual') or 0.0) * 100))
                    meio_fin = f"conta_{id_conta}" if id_conta else 'pix'
                    if status in {'PAUSADO', 'QUITADO'}:
                        _remover_lancamento_contrato_mes(conn, uid, tipo='financiamento', contrato_id=financiamento_id, competencia=competencia)
                    else:
                        _garantir_lancamento_contrato_mes(conn, uid, tipo='financiamento', contrato_id=financiamento_id, competencia=competencia, descricao=f"Parcela financiamento — {nome}", valor_centavos=prest_cent, data_base=data_base, meio=meio_fin, id_categoria=id_categoria)
                        _definir_pagamento_lancamento_implantacao(conn, uid, tipo='financiamento', contrato_id=financiamento_id, competencia=competencia, pago=(status_mes_fin == 'pago'))
                except Exception as e:
                    _log.warning('[implantacao] obrigacao financiamento %s/%s: %s', uid, financiamento_id, e)
                conn.execute("UPDATE implantacao_inicial SET etapa_contratos_concluida=1, updated_at=datetime('now') WHERE usuario_id=?", (uid,))
                flash('Financiamento sincronizado na implantação.', 'success')
            elif acao == 'salvar_consorcio_inicial':
                consorcio_id = _safe_int(request.form.get('consorcio_id') or 0, 0)
                nome = (request.form.get('nome_consorcio') or '').strip()
                if not nome and consorcio_id <= 0:
                    flash('Informe a descrição do consórcio.', 'warning')
                    return redirect(url_for('config.implantacao_inicial'))
                valor_credito = max(0, _parse_centavos(request.form.get('valor_credito_consorcio')))
                parcela_atual = _safe_int(request.form.get('parcela_atual_consorcio') or 0, 0, min_value=0)
                total_parcelas = _safe_int(request.form.get('total_parcelas_consorcio') or 1, 1, min_value=1)
                parcela_valor = max(0, _parse_centavos(request.form.get('parcela_valor_consorcio')))
                taxa_adm = float((request.form.get('taxa_adm_pct_consorcio') or '0').replace(',', '.')) if (request.form.get('taxa_adm_pct_consorcio') or '').strip() else 0.0
                contemplado = 1 if request.form.get('contemplado_consorcio') else 0
                status = (request.form.get('status_consorcio') or 'EM_ANDAMENTO').strip().upper()
                data_inicio = _safe_ymd(request.form.get('data_inicio_consorcio') or data_base) or data_base
                id_conta = _safe_int(request.form.get('id_conta_consorcio') or 0, 0) or None
                id_categoria = _safe_int(request.form.get('id_categoria_consorcio') or 0, 0) or None
                status_mes_cons = (request.form.get('status_mes_consorcio') or 'pendente').strip().lower()
                if status_mes_cons not in {'pendente', 'pago'}:
                    status_mes_cons = 'pendente'
                acumulado = parcela_atual * parcela_valor
                if consorcio_id > 0:
                    row = conn.execute("SELECT id, nome, id_patrimonio_projeto, id_patrimonio_bem FROM consorcios WHERE id=? AND usuario_id=?", (consorcio_id, uid)).fetchone()
                    if not row:
                        flash('Consórcio selecionado é inválido.', 'warning')
                        return redirect(url_for('config.implantacao_inicial'))
                    projeto_id = row['id_patrimonio_projeto'] if 'id_patrimonio_projeto' in row.keys() else None
                    bem_id = row['id_patrimonio_bem'] if 'id_patrimonio_bem' in row.keys() else None
                    conn.execute("UPDATE consorcios SET nome=?, valor_credito=?, parcela_valor=?, total_parcelas=?, taxa_adm_pct=?, data_inicio=?, id_categoria=?, id_conta=?, parcela_atual=?, contemplado=?, status=?, ativo=? WHERE id=? AND usuario_id=?", (nome or row['nome'], valor_credito, parcela_valor, total_parcelas, taxa_adm, data_inicio, id_categoria, id_conta, parcela_atual, contemplado, status, 0 if status == 'PAUSADO' else 1, consorcio_id, uid))
                else:
                    cur = conn.execute("INSERT INTO consorcios (usuario_id, nome, valor_credito, parcela_valor, total_parcelas, taxa_adm_pct, data_inicio, id_categoria, id_conta, parcela_atual, contemplado, lance_valor, ativo, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)", (uid, nome, valor_credito, parcela_valor, total_parcelas, taxa_adm, data_inicio, id_categoria, id_conta, parcela_atual, contemplado, 0 if status == 'PAUSADO' else 1, status))
                    consorcio_id = int(cur.lastrowid)
                    projeto_id = None
                    bem_id = None
                projeto_id, bem_id = _upsert_patrimonio_consorcio(conn, uid, nome, valor_credito, acumulado, projeto_id, bem_id, bool(contemplado))
                conn.execute("UPDATE consorcios SET id_patrimonio_projeto=?, id_patrimonio_bem=? WHERE id=? AND usuario_id=?", (projeto_id, bem_id, consorcio_id, uid))
                conn.execute(
                    "INSERT INTO implantacao_consorcios_snapshot (usuario_id, consorcio_id, nome, data_base, parcela_atual, total_parcelas, valor_credito, contemplado, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(usuario_id, consorcio_id) DO UPDATE SET nome=excluded.nome, data_base=excluded.data_base, parcela_atual=excluded.parcela_atual, total_parcelas=excluded.total_parcelas, valor_credito=excluded.valor_credito, contemplado=excluded.contemplado, status=excluded.status, created_at=datetime('now')",
                    (uid, consorcio_id, nome, data_base, parcela_atual, total_parcelas, valor_credito, contemplado, status),
                )
                # BUG-FIX: Definir competencia para o bloco de consórcio (variável não era inicializada aqui)
                competencia = (request.form.get('competencia_ym') or data_base[:7]).strip()[:7]
                # PATCH: Definir competencia para o bloco de consórcio (UnboundLocalError em produção)
                competencia = (request.form.get('competencia_ym') or data_base[:7]).strip()[:7]
                # PATCH-v3: Definir competencia (UnboundLocalError em produção)
                competencia = (request.form.get('competencia_ym') or data_base[:7]).strip()[:7]
                try:
                    meio_con = f"conta_{id_conta}" if id_conta else 'pix'
                    if status in {'PAUSADO', 'QUITADO'} or parcela_atual >= total_parcelas:
                        _remover_lancamento_contrato_mes(conn, uid, tipo='consorcio', contrato_id=consorcio_id, competencia=competencia)
                    else:
                        _garantir_lancamento_contrato_mes(conn, uid, tipo='consorcio', contrato_id=consorcio_id, competencia=competencia, descricao=f"Parcela consórcio — {nome}", valor_centavos=parcela_valor, data_base=data_base, meio=meio_con, id_categoria=id_categoria)
                        _definir_pagamento_lancamento_implantacao(conn, uid, tipo='consorcio', contrato_id=consorcio_id, competencia=competencia, pago=(status_mes_cons == 'pago'))
                except Exception as e:
                    _log.warning('[implantacao] obrigacao consorcio %s/%s: %s', uid, consorcio_id, e)
                conn.execute("UPDATE implantacao_inicial SET etapa_contratos_concluida=1, updated_at=datetime('now') WHERE usuario_id=?", (uid,))
                flash('Consórcio sincronizado na implantação.', 'success')
            elif acao == 'salvar_divida_inicial':
                patrimonio_id = _safe_int(request.form.get('divida_patrimonio_id') or 0, 0)
                descricao = (request.form.get('descricao_divida') or '').strip()
                if not descricao and patrimonio_id <= 0:
                    flash('Informe a descrição da dívida.', 'warning')
                    return redirect(url_for('config.implantacao_inicial'))
                credor = (request.form.get('credor_divida') or '').strip()
                saldo_devedor = max(0, _parse_centavos(request.form.get('saldo_devedor_divida')))
                parcela_ref = max(0, _parse_centavos(request.form.get('parcela_referencia_divida')))
                status = (request.form.get('status_divida') or 'EM_ANDAMENTO').strip().upper()
                status_mes_div = (request.form.get('status_mes_divida') or 'pendente').strip().lower()
                if status_mes_div not in {'pendente', 'pago'}:
                    status_mes_div = 'pendente'
                ativo_divida = 0 if status == 'PAUSADO' else 1
                if patrimonio_id > 0:
                    row = conn.execute("SELECT id, descricao FROM patrimonio WHERE id=? AND usuario_id=?", (patrimonio_id, uid)).fetchone()
                    if not row:
                        flash('Dívida selecionada é inválida.', 'warning')
                        return redirect(url_for('config.implantacao_inicial'))
                    if 'ativo' in patrimonio_cols:
                        conn.execute("UPDATE patrimonio SET tipo='divida', descricao=?, instituicao=?, saldo_devedor=?, valor=?, ativo=?, data_atualizacao=? WHERE id=? AND usuario_id=?", (descricao or row['descricao'], credor, saldo_devedor, parcela_ref, ativo_divida, data_base, patrimonio_id, uid))
                    else:
                        conn.execute("UPDATE patrimonio SET tipo='divida', descricao=?, instituicao=?, saldo_devedor=?, valor=?, data_atualizacao=? WHERE id=? AND usuario_id=?", (descricao or row['descricao'], credor, saldo_devedor, parcela_ref, data_base, patrimonio_id, uid))
                else:
                    if 'ativo' in patrimonio_cols:
                        cur = conn.execute("INSERT INTO patrimonio (tipo, descricao, instituicao, valor, acumulado, classe_investimento, saldo_devedor, ativo, data_atualizacao, prazo_projeto, ano_alvo, usuario_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", ('divida', descricao, credor, parcela_ref, 0, None, saldo_devedor, ativo_divida, data_base, None, None, uid))
                    else:
                        cur = conn.execute("INSERT INTO patrimonio (tipo, descricao, instituicao, valor, acumulado, classe_investimento, saldo_devedor, data_atualizacao, prazo_projeto, ano_alvo, usuario_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)", ('divida', descricao, credor, parcela_ref, 0, None, saldo_devedor, data_base, None, None, uid))
                    patrimonio_id = int(cur.lastrowid)
                conn.execute(
                    "INSERT INTO implantacao_dividas_snapshot (usuario_id, patrimonio_id, descricao, instituicao, saldo_devedor, status, data_base) VALUES (?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(usuario_id, patrimonio_id) DO UPDATE SET descricao=excluded.descricao, instituicao=excluded.instituicao, saldo_devedor=excluded.saldo_devedor, status=excluded.status, data_base=excluded.data_base, created_at=datetime('now')",
                    (uid, patrimonio_id, descricao, credor, saldo_devedor, status, data_base),
                )
                try:
                    if status in {'PAUSADO', 'QUITADO'} or parcela_ref <= 0:
                        _remover_lancamento_contrato_mes(conn, uid, tipo='divida', contrato_id=patrimonio_id, competencia=competencia)
                    else:
                        _garantir_lancamento_contrato_mes(conn, uid, tipo='divida', contrato_id=patrimonio_id, competencia=competencia, descricao=f"Parcela dívida — {descricao or credor or f'Dívida #{patrimonio_id}'}", valor_centavos=parcela_ref, data_base=data_base, meio='dinheiro', id_categoria=None)
                        _definir_pagamento_lancamento_implantacao(conn, uid, tipo='divida', contrato_id=patrimonio_id, competencia=competencia, pago=(status_mes_div == 'pago'))
                except Exception as e:
                    _log.warning('[implantacao] obrigacao divida %s/%s: %s', uid, patrimonio_id, e)
                conn.execute("UPDATE implantacao_inicial SET etapa_contratos_concluida=1, updated_at=datetime('now') WHERE usuario_id=?", (uid,))
                flash('Dívida sincronizada na implantação.', 'success')
            elif acao == 'marcar_sem_contratos':
                conn.execute("UPDATE implantacao_inicial SET etapa_contratos_concluida=1, updated_at=datetime('now') WHERE usuario_id=?", (uid,))
                flash('Etapa de contratos marcada como concluída.', 'success')
            elif acao == 'salvar_patrimonio_inicial':
                patrimonio_id = _safe_int(request.form.get('patrimonio_id') or 0, 0)
                tipo = (request.form.get('tipo_patrimonio') or 'bem').strip().lower()
                descricao = (request.form.get('descricao_patrimonio') or '').strip()
                if not descricao and patrimonio_id <= 0:
                    flash('Informe a descrição do item patrimonial.', 'warning')
                    return redirect(url_for('config.implantacao_inicial'))
                instituicao = (request.form.get('instituicao_patrimonio') or '').strip()
                valor_ref = max(0, _parse_centavos(request.form.get('valor_referencia_patrimonio')))
                acumulado = max(0, _parse_centavos(request.form.get('acumulado_patrimonio')))
                classe = (request.form.get('classe_investimento') or '').strip() or None
                prazo_proj = (request.form.get('prazo_projeto') or '').strip() or None
                ano_alvo = _safe_int(request.form.get('ano_alvo') or 0, 0, min_value=0) or None
                if patrimonio_id > 0:
                    row = conn.execute("SELECT id, descricao FROM patrimonio WHERE id=? AND usuario_id=?", (patrimonio_id, uid)).fetchone()
                    if not row:
                        flash('Item patrimonial selecionado é inválido.', 'warning')
                        return redirect(url_for('config.implantacao_inicial'))
                    descricao = descricao or row['descricao']
                    conn.execute("UPDATE patrimonio SET tipo=?, descricao=?, instituicao=?, valor=?, acumulado=?, classe_investimento=?, data_atualizacao=?, prazo_projeto=?, ano_alvo=? WHERE id=? AND usuario_id=?", (tipo, descricao, instituicao, valor_ref, acumulado, classe, data_base, prazo_proj, ano_alvo, patrimonio_id, uid))
                else:
                    cur = conn.execute("INSERT INTO patrimonio (tipo, descricao, instituicao, valor, acumulado, classe_investimento, saldo_devedor, data_atualizacao, prazo_projeto, ano_alvo, usuario_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)", (tipo, descricao, instituicao, valor_ref, acumulado, classe, 0, data_base, prazo_proj, ano_alvo, uid))
                    patrimonio_id = int(cur.lastrowid)
                conn.execute(
                    "INSERT INTO implantacao_patrimonio_snapshot (usuario_id, patrimonio_id, tipo, descricao, instituicao, valor_referencia, acumulado, classe_investimento, prazo_projeto, ano_alvo, data_base) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(usuario_id, patrimonio_id) DO UPDATE SET tipo=excluded.tipo, descricao=excluded.descricao, instituicao=excluded.instituicao, valor_referencia=excluded.valor_referencia, acumulado=excluded.acumulado, classe_investimento=excluded.classe_investimento, prazo_projeto=excluded.prazo_projeto, ano_alvo=excluded.ano_alvo, data_base=excluded.data_base, created_at=datetime('now')",
                    (uid, patrimonio_id, tipo, descricao, instituicao, valor_ref, acumulado, classe, prazo_proj, ano_alvo, data_base),
                )
                conn.execute("UPDATE implantacao_inicial SET etapa_patrimonio_concluida=1, updated_at=datetime('now') WHERE usuario_id=?", (uid,))
                flash('Patrimônio sincronizado na implantação.', 'success')
            elif acao == 'marcar_sem_patrimonio':
                conn.execute("UPDATE implantacao_inicial SET etapa_patrimonio_concluida=1, updated_at=datetime('now') WHERE usuario_id=?", (uid,))
                flash('Etapa patrimonial marcada como concluída.', 'success')
            elif acao == 'remover_implantacao_item':
                item_tipo = (request.form.get('item_tipo') or '').strip().lower()
                item_id = _safe_int(request.form.get('item_id') or 0, 0)
                competencia = (data_base or date.today().isoformat())[:7]
                if item_id <= 0 or item_tipo not in {'conta','cartao','recorrente','financiamento','consorcio','divida','patrimonio'}:
                    flash('Item inválido para remoção.', 'warning')
                    return redirect(url_for('config.implantacao_inicial'))
                if item_tipo == 'conta':
                    conn.execute("DELETE FROM implantacao_contas_snapshot WHERE usuario_id=? AND conta_id=?", (uid, item_id))
                elif item_tipo == 'cartao':
                    conn.execute("DELETE FROM implantacao_cartoes_snapshot WHERE usuario_id=? AND cartao_id=?", (uid, item_id))
                elif item_tipo == 'recorrente':
                    conn.execute("DELETE FROM implantacao_recorrentes_snapshot WHERE usuario_id=? AND recorrente_id=?", (uid, item_id))
                    try:
                        _resetar_execucoes_recorrente_mes(conn, uid, item_id, competencia)
                    except Exception as e:
                        _log.warning('[implantacao] reset execucoes recorrente %s/%s: %s', uid, item_id, e)
                elif item_tipo == 'financiamento':
                    conn.execute("DELETE FROM implantacao_financiamentos_snapshot WHERE usuario_id=? AND financiamento_id=?", (uid, item_id))
                    try:
                        _remover_lancamento_contrato_mes(conn, uid, tipo='financiamento', contrato_id=item_id, competencia=competencia)
                    except Exception as _e:
                        _log.warning('[implantacao] remover lancamento financiamento %s: %s', item_id, _e)
                    # PATCH-v3: Limpar patrimônio vinculado + proteção contra crash
                    try:
                        fin_row = conn.execute("SELECT id_patrimonio_bem, id_patrimonio_divida FROM financiamentos WHERE id=? AND usuario_id=?", (item_id, uid)).fetchone()
                        if fin_row:
                            bem_id = fin_row['id_patrimonio_bem'] if 'id_patrimonio_bem' in fin_row.keys() else None
                            div_id = fin_row['id_patrimonio_divida'] if 'id_patrimonio_divida' in fin_row.keys() else None
                            if bem_id:
                                conn.execute("DELETE FROM patrimonio WHERE id=? AND usuario_id=?", (bem_id, uid))
                            if div_id:
                                conn.execute("DELETE FROM patrimonio WHERE id=? AND usuario_id=?", (div_id, uid))
                    except Exception as _e:
                        _log.warning('[implantacao] cleanup patrimonio financiamento %s: %s', item_id, _e)
                    conn.execute("DELETE FROM financiamentos WHERE id=? AND usuario_id=?", (item_id, uid))
                elif item_tipo == 'consorcio':
                    conn.execute("DELETE FROM implantacao_consorcios_snapshot WHERE usuario_id=? AND consorcio_id=?", (uid, item_id))
                    try:
                        _remover_lancamento_contrato_mes(conn, uid, tipo='consorcio', contrato_id=item_id, competencia=competencia)
                    except Exception as _e:
                        _log.warning('[implantacao] remover lancamento consorcio %s: %s', item_id, _e)
                    # PATCH-v3 FIX: sqlite3.Row não tem .get() → usar bracket access com .keys()
                    try:
                        con_row = conn.execute("SELECT id_patrimonio_projeto, id_patrimonio_bem FROM consorcios WHERE id=? AND usuario_id=?", (item_id, uid)).fetchone()
                        if con_row:
                            proj_id = con_row['id_patrimonio_projeto'] if 'id_patrimonio_projeto' in con_row.keys() else None
                            bem_id = con_row['id_patrimonio_bem'] if 'id_patrimonio_bem' in con_row.keys() else None
                            if proj_id:
                                conn.execute("DELETE FROM patrimonio WHERE id=? AND usuario_id=?", (proj_id, uid))
                            if bem_id:
                                conn.execute("DELETE FROM patrimonio WHERE id=? AND usuario_id=?", (bem_id, uid))
                    except Exception as _e:
                        _log.warning('[implantacao] cleanup patrimonio consorcio %s: %s', item_id, _e)
                    conn.execute("DELETE FROM consorcios WHERE id=? AND usuario_id=?", (item_id, uid))
                elif item_tipo == 'divida':
                    conn.execute("DELETE FROM implantacao_dividas_snapshot WHERE usuario_id=? AND patrimonio_id=?", (uid, item_id))
                    _remover_lancamento_contrato_mes(conn, uid, tipo='divida', contrato_id=item_id, competencia=competencia)
                    conn.execute("DELETE FROM patrimonio WHERE id=? AND usuario_id=? AND lower(tipo)='divida'", (item_id, uid))
                elif item_tipo == 'patrimonio':
                    conn.execute("DELETE FROM implantacao_patrimonio_snapshot WHERE usuario_id=? AND patrimonio_id=?", (uid, item_id))
                    conn.execute("DELETE FROM patrimonio WHERE id=? AND usuario_id=? AND lower(tipo) IN ('bem','investimento','reserva','projeto')", (item_id, uid))
                flash('Item removido da implantação.', 'success')
            elif acao == 'concluir_revisao_implantacao':
                conn.execute("UPDATE implantacao_inicial SET revisao_concluida=1, updated_at=datetime('now') WHERE usuario_id=?", (uid,))
                flash('Revisão da implantação concluída.', 'success')
            conn.commit()
            return redirect(url_for('config.implantacao_inicial'))

        resumo_row = dict(conn.execute("SELECT * FROM implantacao_inicial WHERE usuario_id=?", (uid,)).fetchone())
        resumo = {
            'data_base': _safe_ymd(resumo_row.get('data_base')) or date.today().isoformat(),
            'conta_principal_id': int(resumo_row.get('conta_principal_id') or 0) or None,
            'etapa_contas_concluida': int(resumo_row.get('etapa_contas_concluida') or 0) == 1,
            'etapa_cartoes_concluida': int(resumo_row.get('etapa_cartoes_concluida') or 0) == 1,
            'etapa_recorrencias_concluida': int(resumo_row.get('etapa_recorrencias_concluida') or 0) == 1,
            'etapa_contratos_concluida': int(resumo_row.get('etapa_contratos_concluida') or 0) == 1,
            'etapa_patrimonio_concluida': int(resumo_row.get('etapa_patrimonio_concluida') or 0) == 1,
            'revisao_concluida': int(resumo_row.get('revisao_concluida') or 0) == 1,
        }
        competencia_implantacao = resumo['data_base'][:7]
        contas_rows = [dict(r) for r in conn.execute("SELECT id, nome, saldo_atual FROM contas WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall()]
        for r in contas_rows:
            r['saldo_atual'] = _centavos_to_reais(r.get('saldo_atual'), 0.0)
        cartoes_rows = [dict(r) for r in conn.execute("SELECT c.*, co.nome AS conta_nome FROM cartoes c LEFT JOIN contas co ON co.id=c.id_conta AND co.usuario_id=c.usuario_id WHERE c.usuario_id=? ORDER BY c.nome", (uid,)).fetchall()]
        for r in cartoes_rows:
            r['limite'] = _centavos_to_reais(r.get('limite'), 0.0)
        contas_impl_cols = _table_cols(conn, 'implantacao_contas_snapshot')
        order_impl_contas = []
        if 'is_principal' in contas_impl_cols:
            order_impl_contas.append('COALESCE(is_principal,0) DESC')
        if 'conta_nome' in contas_impl_cols:
            order_impl_contas.append('conta_nome')
        else:
            order_impl_contas.append('conta_id')
        snapshots = fetch_snapshot_rows(
            conn,
            uid,
            'implantacao_contas_snapshot',
            order_candidates=[
                ('is_principal', 'COALESCE(is_principal,0) DESC'),
                ('conta_nome', 'conta_nome'),
                ('conta_id', 'conta_id'),
            ],
            contexto='config:implantacao_contas_snapshot:list',
        )
        saldo_total_c = 0
        for r in snapshots:
            saldo_total_c += int(r.get('saldo_disponivel') or 0)
            r['saldo_inicial'] = _centavos_to_reais(r.get('saldo_inicial'), 0.0)
            r['saldo_disponivel'] = _centavos_to_reais(r.get('saldo_disponivel'), 0.0)
        cart_cols = _table_cols(conn, 'implantacao_cartoes_snapshot')
        order_impl_cartoes = 'cartao_nome' if 'cartao_nome' in cart_cols else 'cartao_id'
        cartao_snapshots = fetch_snapshot_rows(
            conn,
            uid,
            'implantacao_cartoes_snapshot',
            order_candidates=[('cartao_nome', 'cartao_nome'), ('cartao_id', 'cartao_id')],
            contexto='config:implantacao_cartoes_snapshot:list',
        )
        limite_utilizado_total = 0
        fatura_aberta_total = 0
        for r in cartao_snapshots:
            lt = int(r.get('limite_total') or 0)
            lu = int(r.get('limite_utilizado') or 0)
            fa = int(r.get('fatura_aberta') or 0)
            r['mes_fatura_aberta'] = _competencia_snapshot_cartao(r)
            limite_utilizado_total += lu
            fatura_aberta_total += fa
            r['limite_utilizado'] = _centavos_to_reais(lu, 0.0)
            r['limite_disponivel'] = _centavos_to_reais(max(0, lt - lu), 0.0)
            r['fatura_aberta'] = _centavos_to_reais(fa, 0.0)
            r['pct_uso'] = round((lu / lt) * 100, 1) if lt > 0 else 0.0
        recorrentes_existentes = [dict(r) for r in conn.execute("SELECT id, descricao, valor FROM recorrentes WHERE usuario_id=? ORDER BY descricao", (uid,)).fetchall()]
        for r in recorrentes_existentes:
            r['valor'] = _centavos_to_reais(r.get('valor'), 0.0)
        rec_cols = _table_cols(conn, 'implantacao_recorrentes_snapshot')
        order_impl_rec = 'descricao' if 'descricao' in rec_cols else 'recorrente_id'
        recorrente_snapshots = fetch_snapshot_rows(
            conn,
            uid,
            'implantacao_recorrentes_snapshot',
            order_candidates=[('descricao', 'descricao'), ('recorrente_id', 'recorrente_id')],
            contexto='config:implantacao_recorrentes_snapshot:list',
        )
        for r in recorrente_snapshots:
            r['valor'] = _centavos_to_reais(r.get('valor'), 0.0)
            r['frequencia_label'] = {'mensal': 'Mensal', 'semanal': 'Semanal', 'anual': 'Anual'}.get((r.get('frequencia') or 'mensal').lower(), 'Mensal')
            r['meio_label'] = r.get('meio_label') or 'Dinheiro'
            reflexo_key, reflexo_label = _status_implantacao_recorrente_mes(conn, uid, int(r.get('recorrente_id') or 0), competencia_implantacao)
            r['reflexo_key'] = reflexo_key
            r['reflexo_label'] = reflexo_label
        financiamentos_existentes = []
        for r in conn.execute("SELECT id, nome, valor_total FROM financiamentos WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall():
            d = dict(r)
            d['valor_total'] = _centavos_to_reais(d.get('valor_total'), 0.0)
            financiamentos_existentes.append(d)
        fin_snap_cols = _table_cols(conn, 'implantacao_financiamentos_snapshot')
        order_impl_fin = 'nome' if 'nome' in fin_snap_cols else 'financiamento_id'
        financiamento_snapshots = fetch_snapshot_rows(
            conn,
            uid,
            'implantacao_financiamentos_snapshot',
            order_candidates=[('nome', 'nome'), ('financiamento_id', 'financiamento_id')],
            contexto='config:implantacao_financiamentos_snapshot:list',
        )
        saldo_devedor_total_c = 0
        for r in financiamento_snapshots:
            saldo_snapshot_cent = int(r.get('saldo_devedor_snapshot') or 0)
            saldo_devedor_total_c += saldo_snapshot_cent
            status_key, status_reflexo, delta_saldo = _status_implantacao_financiamento(conn, uid, int(r.get('financiamento_id') or 0), saldo_snapshot_cent, competencia_implantacao)
            r['saldo_devedor_snapshot'] = _centavos_to_reais(saldo_snapshot_cent, 0.0)
            r['status_label'] = _label_status_financiamento(r.get('status') or 'EM_ANDAMENTO')
            r['reflexo_key'] = status_key
            r['reflexo_label'] = status_reflexo
            r['delta_saldo'] = delta_saldo
        consorcios_existentes = []
        for r in conn.execute("SELECT id, nome, valor_credito FROM consorcios WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall():
            d = dict(r)
            d['valor_credito'] = _centavos_to_reais(d.get('valor_credito'), 0.0)
            consorcios_existentes.append(d)
        cons_snap_cols = _table_cols(conn, 'implantacao_consorcios_snapshot')
        order_impl_cons = 'nome' if 'nome' in cons_snap_cols else 'consorcio_id'
        consorcio_snapshots = fetch_snapshot_rows(
            conn,
            uid,
            'implantacao_consorcios_snapshot',
            order_candidates=[('nome', 'nome'), ('consorcio_id', 'consorcio_id')],
            contexto='config:implantacao_consorcios_snapshot:list',
        )
        for r in consorcio_snapshots:
            status_key, status_reflexo, delta_parcelas = _status_implantacao_consorcio(conn, uid, int(r.get('consorcio_id') or 0), int(r.get('parcela_atual') or 0), competencia_implantacao)
            r['valor_credito'] = _centavos_to_reais(r.get('valor_credito'), 0.0)
            r['status_label'] = _label_status_consorcio(r.get('status') or 'EM_ANDAMENTO')
            r['reflexo_key'] = status_key
            r['reflexo_label'] = status_reflexo
            r['delta_parcelas'] = delta_parcelas
        dividas_existentes = []
        for r in conn.execute("SELECT id, descricao, saldo_devedor FROM patrimonio WHERE usuario_id=? AND lower(tipo)='divida' ORDER BY descricao", (uid,)).fetchall():
            d = dict(r)
            d['saldo_devedor'] = _centavos_to_reais(d.get('saldo_devedor'), 0.0)
            dividas_existentes.append(d)
        div_snap_cols = _table_cols(conn, 'implantacao_dividas_snapshot')
        order_impl_div = 'descricao' if 'descricao' in div_snap_cols else 'patrimonio_id'
        divida_snapshots = fetch_snapshot_rows(
            conn,
            uid,
            'implantacao_dividas_snapshot',
            order_candidates=[('descricao', 'descricao'), ('patrimonio_id', 'patrimonio_id')],
            contexto='config:implantacao_dividas_snapshot:list',
        )
        for r in divida_snapshots:
            saldo_cent = int(r.get('saldo_devedor') or 0)
            saldo_devedor_total_c += saldo_cent
            atual = conn.execute("SELECT saldo_devedor, valor FROM patrimonio WHERE id = ? AND usuario_id = ?", (int(r.get('patrimonio_id') or 0), uid)).fetchone()
            saldo_atual = int((atual['saldo_devedor'] if atual else 0) or 0)
            reflexo_key, reflexo_label = _status_obrigacao_contrato_mes(conn, uid, tipo='divida', contrato_id=int(r.get('patrimonio_id') or 0), competencia=competencia_implantacao)
            r['saldo_devedor'] = _centavos_to_reais(saldo_cent, 0.0)
            r['saldo_atual'] = _centavos_to_reais(saldo_atual, 0.0)
            r['delta_saldo'] = _centavos_to_reais(saldo_cent - saldo_atual, 0.0)
            r['status_label'] = _label_status_financiamento(r.get('status') or 'EM_ANDAMENTO')
            r['reflexo_key'] = reflexo_key
            r['reflexo_label'] = reflexo_label
        patrimonio_rows = [dict(r) for r in conn.execute("SELECT id, tipo, descricao, instituicao, valor, acumulado, ano_alvo FROM patrimonio WHERE usuario_id=? AND lower(tipo) IN ('bem','investimento','reserva','projeto') ORDER BY descricao", (uid,)).fetchall()]
        patrimonio_existentes = []
        for d in patrimonio_rows:
            d['valor'] = _centavos_to_reais(d.get('valor'), 0.0)
            patrimonio_existentes.append(d)
        pat_snap_cols = _table_cols(conn, 'implantacao_patrimonio_snapshot')
        order_impl_pat = 'descricao' if 'descricao' in pat_snap_cols else 'patrimonio_id'
        patrimonio_snapshots = fetch_snapshot_rows(
            conn,
            uid,
            'implantacao_patrimonio_snapshot',
            order_candidates=[('descricao', 'descricao'), ('patrimonio_id', 'patrimonio_id')],
            contexto='config:implantacao_patrimonio_snapshot:list',
        )
        ativos_iniciais_c = 0
        for r in patrimonio_snapshots:
            valor_ref_cent = int(r.get('valor_referencia') or 0)
            acum_cent = int(r.get('acumulado') or 0)
            ativos_iniciais_c += valor_ref_cent + acum_cent
            atual = conn.execute("SELECT valor, acumulado FROM patrimonio WHERE id = ? AND usuario_id = ?", (int(r.get('patrimonio_id') or 0), uid)).fetchone()
            valor_atual_cent = int((atual['valor'] if atual else 0) or 0)
            acum_atual_cent = int((atual['acumulado'] if atual else 0) or 0)
            r['valor_referencia'] = _centavos_to_reais(valor_ref_cent, 0.0)
            r['acumulado'] = _centavos_to_reais(acum_cent, 0.0)
            r['valor_atual'] = _centavos_to_reais(valor_atual_cent, 0.0)
            r['acumulado_atual'] = _centavos_to_reais(acum_atual_cent, 0.0)
            r['tipo_label'] = _tipo_label_patrimonio(r.get('tipo'))
        recorrencias_pagas_mes = sum(1 for r in recorrente_snapshots if str(r.get('status_mes') or '').lower() == 'pago')
        recorrencias_refletidas = sum(1 for r in recorrente_snapshots if r.get('reflexo_key') in {'pago', 'pendente'})
        financiamentos_evoluidos = sum(1 for r in financiamento_snapshots if r.get('reflexo_key') == 'evoluiu')
        consorcios_evoluidos = sum(1 for r in consorcio_snapshots if r.get('reflexo_key') == 'evoluiu')
        resumo.update({
            'contas_sincronizadas': len(snapshots),
            'saldo_total': _centavos_to_reais(saldo_total_c, 0.0),
            'cartoes_sincronizados': len(cartao_snapshots),
            'limite_utilizado': _centavos_to_reais(limite_utilizado_total, 0.0),
            'fatura_aberta_total': _centavos_to_reais(fatura_aberta_total, 0.0),
            'recorrencias_sincronizadas': len(recorrente_snapshots),
            'recorrencias_pagas_mes': recorrencias_pagas_mes,
            'financiamentos_sincronizados': len(financiamento_snapshots),
            'consorcios_sincronizados': len(consorcio_snapshots),
            'dividas_sincronizadas': len(divida_snapshots),
            'patrimonio_sincronizado': len(patrimonio_snapshots),
            'ativos_iniciais': _centavos_to_reais(ativos_iniciais_c, 0.0),
            'saldo_devedor_total': _centavos_to_reais(saldo_devedor_total_c, 0.0),
            'patrimonio_liquido_inicial': _centavos_to_reais(ativos_iniciais_c - saldo_devedor_total_c - fatura_aberta_total, 0.0),
            'recorrencias_refletidas': recorrencias_refletidas,
            'financiamentos_evoluidos': financiamentos_evoluidos,
            'consorcios_evoluidos': consorcios_evoluidos,
        })
        alertas = []
        if not snapshots:
            alertas.append('Sincronize ao menos a conta principal e o saldo real da data-base.')
        if not cartao_snapshots:
            alertas.append('Se você já usa cartão, traga limite utilizado e fatura em aberto para o sistema não começar do zero.')
        if not recorrente_snapshots:
            alertas.append('Assinaturas e débitos automáticos em andamento devem ser implantados para projeção e alertas funcionarem direito.')
        categorias = _fetch_categorias_com_subs(conn, uid)

        def _fmt_money_cent(v):
            try:
                return f"{_centavos_to_reais(v, 0.0):.2f}".replace('.', ',')
            except Exception:
                return '0,00'

        fin_status_mes_map = {
            int(r.get('financiamento_id') or 0): ('pago' if _status_obrigacao_contrato_mes(conn, uid, tipo='financiamento', contrato_id=int(r.get('financiamento_id') or 0), competencia=competencia_implantacao)[0] == 'obrigacao_paga' else 'pendente')
            for r in financiamento_snapshots
            if int(r.get('financiamento_id') or 0) > 0
        }
        cons_status_mes_map = {
            int(r.get('consorcio_id') or 0): ('pago' if _status_obrigacao_contrato_mes(conn, uid, tipo='consorcio', contrato_id=int(r.get('consorcio_id') or 0), competencia=competencia_implantacao)[0] == 'obrigacao_paga' else 'pendente')
            for r in consorcio_snapshots
            if int(r.get('consorcio_id') or 0) > 0
        }
        div_status_mes_map = {
            int(r.get('patrimonio_id') or 0): ('pago' if _status_obrigacao_contrato_mes(conn, uid, tipo='divida', contrato_id=int(r.get('patrimonio_id') or 0), competencia=competencia_implantacao)[0] == 'obrigacao_paga' else 'pendente')
            for r in divida_snapshots
            if int(r.get('patrimonio_id') or 0) > 0
        }

        financiamentos_existing_full = []
        for raw in conn.execute("SELECT * FROM financiamentos WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall():
            base = dict(raw)
            info = _enrich_financiamento(base)
            financiamentos_existing_full.append({
                'id': int(base.get('id') or 0),
                'nome': base.get('nome') or '',
                'valor_total': _fmt_money_cent(base.get('valor_total') or 0),
                'valor_entrada': _fmt_money_cent(base.get('valor_entrada') or 0),
                'saldo_devedor': _fmt_money_cent(info.get('saldo_devedor_cent') or 0),
                'taxa_mes': str(base.get('taxa_mes') or '').replace('.', ','),
                'prazo': int(base.get('prazo') or 0),
                'parcelas_pagas': int(base.get('parcelas_pagas') or 0),
                'sistema': base.get('sistema') or 'PRICE',
                'status': base.get('status') or ('PAUSADO' if int(base.get('ativo') or 1) == 0 else 'EM_ANDAMENTO'),
                'data_inicio': base.get('data_inicio') or '',
                'id_conta': int(base.get('id_conta') or 0) or '',
                'id_categoria': int(base.get('id_categoria') or 0) or '',
                'status_mes': fin_status_mes_map.get(int(base.get('id') or 0), 'pendente'),
            })

        consorcios_existing_full = []
        for raw in conn.execute("SELECT * FROM consorcios WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall():
            base = dict(raw)
            consorcios_existing_full.append({
                'id': int(base.get('id') or 0),
                'nome': base.get('nome') or '',
                'valor_credito': _fmt_money_cent(base.get('valor_credito') or 0),
                'parcela_atual': int(base.get('parcela_atual') or 0),
                'total_parcelas': int(base.get('total_parcelas') or 0),
                'parcela_valor': _fmt_money_cent(base.get('parcela_valor') or 0),
                'taxa_adm_pct': str(base.get('taxa_adm_pct') or '').replace('.', ','),
                'status': base.get('status') or ('PAUSADO' if int(base.get('ativo') or 1) == 0 else 'EM_ANDAMENTO'),
                'contemplado': 1 if int(base.get('contemplado') or 0) == 1 else 0,
                'data_inicio': base.get('data_inicio') or '',
                'id_conta': int(base.get('id_conta') or 0) or '',
                'id_categoria': int(base.get('id_categoria') or 0) or '',
                'status_mes': cons_status_mes_map.get(int(base.get('id') or 0), 'pendente'),
            })

        patrimonio_existing_full = []
        for raw in conn.execute("SELECT id, tipo, descricao, instituicao, valor, acumulado, classe_investimento, prazo_projeto, ano_alvo FROM patrimonio WHERE usuario_id=? AND lower(tipo) IN ('bem','investimento','reserva','projeto') ORDER BY descricao", (uid,)).fetchall():
            base = dict(raw)
            patrimonio_existing_full.append({
                'id': int(base.get('id') or 0),
                'tipo': base.get('tipo') or 'bem',
                'descricao': base.get('descricao') or '',
                'instituicao': base.get('instituicao') or '',
                'valor': _fmt_money_cent(base.get('valor') or 0),
                'acumulado': _fmt_money_cent(base.get('acumulado') or 0),
                'classe_investimento': base.get('classe_investimento') or '',
                'prazo_projeto': base.get('prazo_projeto') or '',
                'ano_alvo': int(base.get('ano_alvo') or 0) or '',
            })

        dividas_existing_full = []
        divida_status_snapshot_map = {
            int(r.get('patrimonio_id') or 0): str(r.get('status') or '').strip().upper()
            for r in divida_snapshots
            if int(r.get('patrimonio_id') or 0) > 0
        }
        dividas_query = "SELECT id, descricao, instituicao, saldo_devedor, valor, ativo FROM patrimonio WHERE usuario_id=? AND lower(tipo)='divida' ORDER BY descricao" if 'ativo' in patrimonio_cols else "SELECT id, descricao, instituicao, saldo_devedor, valor FROM patrimonio WHERE usuario_id=? AND lower(tipo)='divida' ORDER BY descricao"
        for raw in conn.execute(dividas_query, (uid,)).fetchall():
            base = dict(raw)
            status_divida = divida_status_snapshot_map.get(int(base.get('id') or 0)) or ('PAUSADO' if int(base.get('ativo') or 1) == 0 else 'EM_ANDAMENTO')
            dividas_existing_full.append({
                'id': int(base.get('id') or 0),
                'descricao': base.get('descricao') or '',
                'instituicao': base.get('instituicao') or '',
                'saldo_devedor': _fmt_money_cent(base.get('saldo_devedor') or 0),
                'parcela_referencia': _fmt_money_cent(base.get('valor') or 0),
                'status': status_divida,
                'status_mes': div_status_mes_map.get(int(base.get('id') or 0), 'pendente'),
            })

        # Build existing data for contas, cartoes, recorrentes (used by Editar buttons in etapas 2-4)
        contas_existing_full = []
        for r in conn.execute("SELECT conta_id, conta_nome, saldo_inicial, COALESCE(is_principal,0) AS is_principal FROM implantacao_contas_snapshot WHERE usuario_id=? ORDER BY conta_nome", (uid,)).fetchall():
            base = dict(r)
            contas_existing_full.append({
                'id': int(base.get('conta_id') or 0),
                'nome': base.get('conta_nome') or '',
                'saldo': _fmt_money_cent(base.get('saldo_inicial') or 0),
                'principal': 1 if int(base.get('is_principal') or 0) == 1 else 0,
            })

        cartoes_existing_full = []
        for r in conn.execute("SELECT cartao_id, cartao_nome, conta_id, mes_fatura_aberta, limite_total, limite_utilizado, fatura_aberta FROM implantacao_cartoes_snapshot WHERE usuario_id=? ORDER BY cartao_nome", (uid,)).fetchall():
            base = dict(r)
            cartao_meta = conn.execute("SELECT dia_fechamento, dia_vencimento FROM cartoes WHERE id=? AND usuario_id=?", (int(base.get('cartao_id') or 0), uid)).fetchone()
            cartoes_existing_full.append({
                'id': int(base.get('cartao_id') or 0),
                'nome': base.get('cartao_nome') or '',
                'id_conta': int(base.get('conta_id') or 0),
                'mes_fatura_aberta': base.get('mes_fatura_aberta') or '',
                'limite_total': _fmt_money_cent(base.get('limite_total') or 0),
                'limite_utilizado': _fmt_money_cent(base.get('limite_utilizado') or 0),
                'fatura_aberta': _fmt_money_cent(base.get('fatura_aberta') or 0),
                'dia_fechamento': int(cartao_meta['dia_fechamento'] or 1) if cartao_meta else 1,
                'dia_vencimento': int(cartao_meta['dia_vencimento'] or 10) if cartao_meta else 10,
            })

        recorrentes_existing_full = []
        for r in conn.execute("SELECT recorrente_id, descricao, valor, meio_pagamento, frequencia, status_mes FROM implantacao_recorrentes_snapshot WHERE usuario_id=? ORDER BY descricao", (uid,)).fetchall():
            base = dict(r)
            rec_meta = conn.execute("SELECT dia_vencimento, id_categoria, id_subcategoria FROM recorrentes WHERE id=? AND usuario_id=?", (int(base.get('recorrente_id') or 0), uid)).fetchone()
            recorrentes_existing_full.append({
                'id': int(base.get('recorrente_id') or 0),
                'descricao': base.get('descricao') or '',
                'valor': _fmt_money_cent(abs(int(base.get('valor') or 0))),
                'meio': base.get('meio_pagamento') or '',
                'frequencia': base.get('frequencia') or 'mensal',
                'status_mes': base.get('status_mes') or 'pendente',
                'dia_vencimento': int(rec_meta['dia_vencimento'] or 1) if rec_meta else 1,
                'id_categoria': int(rec_meta['id_categoria'] or 0) if rec_meta and rec_meta['id_categoria'] else '',
                'id_subcategoria': int(rec_meta['id_subcategoria'] or 0) if rec_meta and rec_meta['id_subcategoria'] else '',
            })

        implantacao_existing_data = {
            'contas': contas_existing_full,
            'cartoes': cartoes_existing_full,
            'recorrentes': recorrentes_existing_full,
            'financiamentos': financiamentos_existing_full,
            'consorcios': consorcios_existing_full,
            'dividas': dividas_existing_full,
            'patrimonio': patrimonio_existing_full,
        }
        conn.commit()
        return render_template(
            'implantacao_inicial.html',
            resumo=resumo,
            alertas=alertas,
            contas=contas_rows,
            cartoes=cartoes_rows,
            categorias=categorias,
            snapshots=snapshots,
            cartao_snapshots=cartao_snapshots,
            recorrentes_existentes=recorrentes_existentes,
            recorrente_snapshots=recorrente_snapshots,
            financiamentos_existentes=financiamentos_existentes,
            financiamento_snapshots=financiamento_snapshots,
            consorcios_existentes=consorcios_existentes,
            consorcio_snapshots=consorcio_snapshots,
            dividas_existentes=dividas_existentes,
            divida_snapshots=divida_snapshots,
            patrimonio_existentes=patrimonio_existentes,
            patrimonio_ativos_existentes=patrimonio_existentes,
            patrimonio_snapshots=patrimonio_snapshots,
            competencia_implantacao=competencia_implantacao,
            implantacao_existing_data=implantacao_existing_data,
            app_version=APP_VERSION,
        )


@bp.route("/categorias", methods=["GET", "POST"])
@login_required
def categorias():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        if request.method == "POST":
            tipo_form = (request.form.get("tipo_form") or "").strip()

            if tipo_form == "categoria":
                nome = (request.form.get("nome") or "").strip()
                tipo = (request.form.get("tipo") or "").strip()
                if not nome:
                    flash("Informe o nome da categoria.", "warning")
                    return redirect(url_for("config.categorias"))
                if tipo not in ("Receita", "Despesa"):
                    flash("Tipo inválido. Use Receita ou Despesa.", "warning")
                    return redirect(url_for("config.categorias"))

                nome = canonicalize_category_name(tipo, nome)
                tipo_key, nome_key = category_match_key(tipo, nome)
                existentes = [dict(r) for r in conn.execute(
                    "SELECT id, nome, tipo, usuario_id, COALESCE(ativo,1) AS ativo FROM categorias WHERE tipo = ? AND (usuario_id = ? OR usuario_id IS NULL)",
                    (tipo, uid),
                ).fetchall()]
                match = next((r for r in existentes if category_match_key(r.get("tipo"), r.get("nome")) == (tipo_key, nome_key)), None)
                if match and int(match.get("ativo") or 1) == 1:
                    flash(f"A categoria '{match.get('nome')}' já existe.", "warning")
                    return redirect(url_for("config.categorias"))
                if match and int(match.get("usuario_id") or 0) == uid:
                    conn.execute("UPDATE categorias SET nome = ?, ativo = 1 WHERE id = ? AND usuario_id = ?", (nome, int(match["id"]), uid))
                    flash("Categoria reativada e padronizada com sucesso.", "success")
                else:
                    conn.execute(
                        "INSERT INTO categorias (nome, tipo, usuario_id) VALUES (?, ?, ?)",
                        (nome, tipo, uid),
                    )

            elif tipo_form == "subcategoria":
                nome_sub = (request.form.get("nome_sub") or "").strip()
                if not nome_sub:
                    flash("Informe o nome da subcategoria.", "warning")
                    return redirect(url_for("config.categorias"))

                cat_id, _ = _validar_categoria_subcategoria(conn, uid, request.form.get("id_categoria"), None)
                if not cat_id:
                    flash("Categoria inválida para criar subcategoria.", "warning")
                    return redirect(url_for("config.categorias"))

                cat_row = conn.execute("SELECT id, nome, tipo FROM categorias WHERE id = ?", (int(cat_id),)).fetchone()
                nome_sub = canonicalize_subcategory_name(cat_row["tipo"], cat_row["nome"], nome_sub)
                _, _, sub_key = subcategory_match_key(cat_row["tipo"], cat_row["nome"], nome_sub)
                existentes = [dict(r) for r in conn.execute(
                    "SELECT s.id, s.nome, s.usuario_id, COALESCE(s.ativo,1) AS ativo, c.nome AS cat_nome, c.tipo AS cat_tipo FROM subcategorias s JOIN categorias c ON c.id = s.id_categoria WHERE s.id_categoria = ? AND (s.usuario_id = ? OR s.usuario_id IS NULL)",
                    (int(cat_id), uid),
                ).fetchall()]
                match = next((r for r in existentes if subcategory_match_key(r.get("cat_tipo"), r.get("cat_nome"), r.get("nome"))[2] == sub_key), None)
                if match and int(match.get("ativo") or 1) == 1:
                    flash(f"A subcategoria '{match.get('nome')}' já existe nesta categoria.", "warning")
                    return redirect(url_for("config.categorias"))
                if match and int(match.get("usuario_id") or 0) == uid:
                    conn.execute("UPDATE subcategorias SET nome = ?, ativo = 1 WHERE id = ? AND usuario_id = ?", (nome_sub, int(match["id"]), uid))
                    flash("Subcategoria reativada e padronizada com sucesso.", "success")
                else:
                    conn.execute(
                        "INSERT INTO subcategorias (nome, id_categoria, usuario_id) VALUES (?, ?, ?)",
                        (nome_sub, int(cat_id), uid),
                    )

            else:
                flash("Ação inválida.", "warning")
                return redirect(url_for("config.categorias"))

            conn.commit()
            return redirect(url_for("config.categorias"))
        
        categorias = _fetch_categorias_visiveis(conn, uid)
        subs_by_cat = _fetch_subcategorias_visiveis(conn, uid, categorias)
        subcategorias = []
        for cat in categorias:
            for sub in subs_by_cat.get(int(cat["id"]), []):
                item = dict(sub)
                item["cat_nome"] = cat.get("nome") or ""
                item["tipo"] = cat.get("tipo") or ""
                subcategorias.append(item)
        return render_template("categorias.html", categorias=[dict(c) for c in categorias], subcategorias=subcategorias)


@bp.route("/api/subcategorias/<int:id_cat>")
@login_required
def api_subcategorias(id_cat: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        categorias = _fetch_categorias_visiveis(conn, uid)
        subs_by_cat = _fetch_subcategorias_visiveis(conn, uid, categorias)
        return jsonify(subs_by_cat.get(int(id_cat), []))


@bp.route("/api/fornecedores")
@login_required
def api_fornecedores():
    with get_db_connection() as conn: return jsonify([r["nome"] for r in conn.execute("SELECT DISTINCT COALESCE(cliente_fornecedor,'') AS nome FROM lancamentos WHERE usuario_id = ? AND cliente_fornecedor IS NOT NULL AND cliente_fornecedor LIKE ? ORDER BY nome LIMIT 20", (int(current_user.id), f"%{(request.args.get('q') or '').strip()}%")).fetchall() if r["nome"]])


def _tipo_lancamento_para_categoria(tipo_lancamento: str) -> str | None:
    tipo = str(tipo_lancamento or '').strip().lower()
    if tipo in {'receita', 'entrada'}:
        return 'Receita'
    if tipo in {'gasto', 'despesa', 'parcelado', 'assinatura', 'fixo', 'saida'}:
        return 'Despesa'
    return None


def _categoria_compativel_com_tipo(conn, cat_id: int | None, tipo_lancamento: str = '') -> bool:
    if not cat_id:
        return False
    tipo_esperado = _tipo_lancamento_para_categoria(tipo_lancamento)
    if not tipo_esperado:
        return True
    try:
        row = conn.execute(
            "SELECT tipo FROM categorias WHERE id = ? AND COALESCE(ativo,1)=1",
            (int(cat_id),),
        ).fetchone()
        tipo_real = str((row['tipo'] if row else '') or '').strip()
        return not tipo_real or tipo_real == tipo_esperado
    except Exception:
        return True


def _resolver_nomes_categoria(conn, cat_id: int | None, sub_id: int | None = None) -> tuple[str | None, str | None]:
    if not cat_id:
        return None, None
    row = conn.execute(
        "SELECT c.nome AS cat_nome, s.nome AS sub_nome FROM categorias c LEFT JOIN subcategorias s ON s.id = ? WHERE c.id = ?",
        (sub_id, cat_id),
    ).fetchone()
    if not row:
        return None, None
    return row['cat_nome'], row['sub_nome']


def _inferir_subcategoria_por_historico(conn, uid: int, descricao: str, cat_id: int | None) -> int | None:
    if not cat_id or not descricao:
        return None
    desc_norm = regex.sub(r'[^a-z0-9 ]', ' ', str(descricao).lower()).strip()
    palavras_busca = {p for p in desc_norm.split() if len(p) >= 3}
    if not palavras_busca:
        return None
    try:
        rows = conn.execute(
            """SELECT id_subcategoria, COUNT(*) AS freq, lower(descricao) AS desc_lower
               FROM lancamentos
               WHERE usuario_id = ?
                 AND id_categoria = ?
                 AND id_subcategoria IS NOT NULL
                 AND date(data_competencia) >= date('now','-365 day')
               GROUP BY id_subcategoria, lower(descricao)
               ORDER BY freq DESC
               LIMIT 300""",
            (uid, int(cat_id)),
        ).fetchall()
    except Exception:
        return None

    melhor_sub = None
    melhor_score = 0.0
    suporte_total = 0.0
    scores = {}
    for row in rows:
        desc_hist = regex.sub(r'[^a-z0-9 ]', ' ', str(row['desc_lower'] or '').lower()).strip()
        palavras_hist = {p for p in desc_hist.split() if len(p) >= 3}
        if not palavras_hist:
            continue
        inter = palavras_busca & palavras_hist
        if not inter:
            continue
        jaccard = len(inter) / max(1, len(palavras_busca | palavras_hist))
        freq = max(1, int(row['freq'] or 0))
        score = jaccard * min(1.8, 0.8 + (freq * 0.12))
        if score < 0.18:
            continue
        sub = int(row['id_subcategoria'])
        scores[sub] = scores.get(sub, 0.0) + score
        suporte_total += score
        if scores[sub] > melhor_score:
            melhor_score = scores[sub]
            melhor_sub = sub
    if melhor_sub and suporte_total > 0 and (melhor_score / suporte_total) >= 0.52:
        return melhor_sub
    return None


def _sugerir_categoria_por_ia(conn, uid: int, descricao: str, valor_cents: int, cfg: dict, tipo_lancamento: str = '') -> dict:
    texto = str(descricao or '').strip()
    if not texto:
        return {}
    tipo_preferido = _tipo_lancamento_para_categoria(tipo_lancamento)
    valor_assinado = abs(int(valor_cents or 0))
    if tipo_preferido != 'Receita':
        valor_assinado = -valor_assinado
    resultado = categorizar_lote(
        conn,
        uid,
        [{'id': -1, 'descricao': texto, 'valor': valor_assinado}],
        cfg,
        tipo_preferido=tipo_preferido,
    )
    sug = next((s for s in (resultado.get('sugestoes') or []) if int(s.get('id') or 0) == -1), None)
    if not sug:
        return {}
    cat_id = sug.get('id_categoria')
    sub_id = sug.get('id_subcategoria')
    if not _categoria_compativel_com_tipo(conn, cat_id, tipo_lancamento):
        return {}
    if cat_id and not sub_id:
        sub_id = _inferir_subcategoria_por_historico(conn, uid, texto, cat_id)
    cat_nome, sub_nome = _resolver_nomes_categoria(conn, cat_id, sub_id)
    return {
        'id_categoria': cat_id,
        'id_subcategoria': sub_id,
        'nome_categoria': cat_nome or sug.get('cat_nome'),
        'nome_subcategoria': sub_nome or sug.get('sub_nome'),
        'confianca': 0.76,
        'fonte_categoria': 'ia',
        'auto_aprovavel': False,
        'convergencia_categoria': None,
        'evidencias_categoria': None,
    }


@bp.route("/api/sugerir_categoria", methods=["GET", "POST"])
@login_required
def api_sugerir_categoria():
    """API unificada de sugestão de categoria/subcategoria.

    Estratégia em cascata:
    1. Regras manuais do usuário.
    2. Aprendizado por feedback + histórico de alta confiança.
    3. Histórico mais permissivo para pré-preenchimento.
    4. IA como fallback compartilhado.

    Resposta: {regra_id, id_categoria, id_subcategoria, nome_categoria, nome_subcategoria,
               confianca, fonte_categoria, auto_aprovavel}
    """
    uid = int(current_user.id)
    payload = request.get_json(silent=True) if request.method == "POST" else None
    if not isinstance(payload, dict):
        payload = request.form if request.method == "POST" and request.form else request.args

    descricao = str(payload.get("descricao") or "").strip()
    fornecedor = str(payload.get("fornecedor") or "").strip()
    valor_str = str(payload.get("valor") or "0").strip()
    meio = str(payload.get("meio_pagamento") or payload.get("meio") or "").strip()
    tipo_lancamento = str(payload.get("tipo_lancamento") or payload.get("tipo") or "").strip().lower()

    try:
        valor_cents = _parse_centavos(valor_str)
    except Exception:
        _log.warning('[config] Falha ao converter valor para sugestão operacional: %r', valor_str)
        valor_cents = 0

    texto_busca = " ".join(p for p in [descricao, fornecedor] if p).strip()
    sugestao = None
    regra_id = None

    with get_db_connection() as conn:
        regra_id, cat_id, sub_id = _apply_regras(conn, uid, descricao, fornecedor)
        if cat_id and not _categoria_compativel_com_tipo(conn, cat_id, tipo_lancamento):
            regra_id, cat_id, sub_id = None, None, None

        nome_categoria = None
        nome_subcategoria = None
        confianca = None
        fonte_categoria = None
        auto_aprovavel = False

        if cat_id:
            if not sub_id:
                sub_id = _inferir_subcategoria_por_historico(conn, uid, texto_busca or descricao, cat_id)
            nome_categoria, nome_subcategoria = _resolver_nomes_categoria(conn, cat_id, sub_id)
            confianca = 1.0
            fonte_categoria = "regra"
            auto_aprovavel = True
        else:
            sugestao = sugerir_categoria_alta_confianca(conn, uid, texto_busca, valor_cents, limiar=0.95, meio_pagamento=meio)
            if sugestao and not _categoria_compativel_com_tipo(conn, sugestao.get("id_categoria"), tipo_lancamento):
                sugestao = None
            if not sugestao:
                sugestao = sugerir_categoria_alta_confianca(conn, uid, texto_busca, valor_cents, limiar=0.78, meio_pagamento=meio)
                if sugestao and not _categoria_compativel_com_tipo(conn, sugestao.get("id_categoria"), tipo_lancamento):
                    sugestao = None
                if sugestao:
                    sugestao["auto_aprovavel"] = bool(sugestao.get("auto_aprovavel")) and float(sugestao.get("confianca") or 0) >= 0.9
                    sugestao["fonte_categoria"] = sugestao.get("fonte_categoria") or "historico"
            if not sugestao and texto_busca:
                cfg = _ensure_user_config(conn, uid)
                sugestao = _sugerir_categoria_por_ia(conn, uid, texto_busca, valor_cents, cfg, tipo_lancamento)

            if sugestao:
                cat_id = sugestao.get("id_categoria")
                sub_id = sugestao.get("id_subcategoria")
                if cat_id and not sub_id:
                    sub_id = _inferir_subcategoria_por_historico(conn, uid, texto_busca, cat_id)
                nome_categoria, nome_subcategoria = _resolver_nomes_categoria(conn, cat_id, sub_id)
                nome_categoria = nome_categoria or sugestao.get("nome_categoria")
                nome_subcategoria = nome_subcategoria or sugestao.get("nome_subcategoria")
                confianca = sugestao.get("confianca")
                fonte_categoria = sugestao.get("fonte_categoria") or "historico"
                auto_aprovavel = bool(sugestao.get("auto_aprovavel"))

        operacao = sugerir_operacao_financeira(
            conn, uid, descricao or fornecedor, fornecedor=fornecedor, valor_centavos=valor_cents, limiar=0.9
        ) or {}

    sugestao_categoria = {
        "id_categoria": cat_id,
        "id_subcategoria": sub_id,
        "nome_categoria": nome_categoria,
        "nome_subcategoria": nome_subcategoria,
        "trilha_categoria": " › ".join([p for p in [nome_categoria, nome_subcategoria] if p]),
        "confianca": confianca,
        "fonte_categoria": fonte_categoria,
        "auto_aprovavel": auto_aprovavel,
        "convergencia_categoria": (sugestao.get("convergencia_categoria") if sugestao else None),
        "evidencias_categoria": (sugestao.get("evidencias_categoria") if sugestao else None),
    }
    meta = construir_meta_sugestao(sugestao_categoria, operacao)

    return jsonify({
        "regra_id": regra_id,
        "tipo_lancamento": tipo_lancamento,
        **sugestao_categoria,
        "sugestao_meio_pagamento": operacao.get("sugestao_meio_pagamento"),
        "rotulo_meio_pagamento": operacao.get("rotulo_meio_pagamento"),
        "periodicidade_recorrencia": operacao.get("periodicidade_recorrencia"),
        "debito_automatico": bool(operacao.get("debito_automatico")),
        "eh_transferencia": bool(operacao.get("eh_transferencia")),
        "transferencia_motivo": operacao.get("transferencia_motivo"),
        "conta_origem_sugerida": operacao.get("conta_origem_sugerida"),
        "confianca_operacional": operacao.get("confianca_operacional"),
        "fonte_operacional": operacao.get("fonte_operacional"),
        "fonte_transferencia": operacao.get("fonte_transferencia"),
        "convergencia_operacional": operacao.get("convergencia_operacional"),
        "evidencias_operacionais": operacao.get("evidencias_operacionais"),
        "auto_aplicar_operacional": bool(operacao.get("auto_aplicar_operacional")),
        **meta,
    })


@bp.route("/deletar_subcategoria/<int:id>", methods=["POST"])
@login_required
def deletar_subcategoria(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        # FIX DB-002: Soft delete em vez de hard delete para não apagar o
        # histórico dos lançamentos antigos (evita ON DELETE SET NULL).
        cat = conn.execute(
            "SELECT id, usuario_id FROM subcategorias WHERE id = ? AND usuario_id = ?",
            (id, uid)
        ).fetchone()
        if not cat:
            flash("Subcategoria não encontrada ou sem permissão para remover.", "warning")
            return redirect(url_for("config.categorias"))
        
        conn.execute("UPDATE subcategorias SET ativo = 0 WHERE id = ? AND usuario_id = ?", (id, uid))
        conn.commit()
        flash("Subcategoria desativada. Histórico de lançamentos mantido.", "info")
    return redirect(url_for("config.categorias"))


@bp.route("/deletar_categoria/<int:id>", methods=["POST"])
@login_required
def deletar_categoria(id: int):
    uid = int(current_user.id)
    with get_db_connection() as conn:
        cat = conn.execute(
            "SELECT id, usuario_id FROM categorias WHERE id = ? AND usuario_id = ?",
            (id, uid)
        ).fetchone()
        if not cat:
            flash("Categoria não encontrada ou sem permissão para remover.", "warning")
            return redirect(url_for("config.categorias"))
        # Desativa a categoria (preserva histórico dos lançamentos)
        conn.execute("UPDATE categorias SET ativo = 0 WHERE id = ? AND usuario_id = ?", (id, uid))
        # Desativa também todas as subcategorias filhas do usuário
        conn.execute("UPDATE subcategorias SET ativo = 0 WHERE id_categoria = ? AND (usuario_id = ? OR usuario_id IS NULL)", (id, uid))
        conn.commit()
        flash("Categoria desativada. Lançamentos antigos preservados.", "info")
    return redirect(url_for("config.categorias"))


@bp.route("/config", methods=["GET", "POST"])
@login_required
def config():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        cfg = _ensure_user_config(conn, uid)
        if request.method == "POST":
            acao = (request.form.get('acao') or '').strip().lower()
            if acao in {'otimizar_banco', 'otimizar_banco_profundo'}:
                try:
                    conn.execute('PRAGMA optimize')
                    conn.execute('ANALYZE')
                    try:
                        conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
                    except Exception:
                        pass
                    if acao == 'otimizar_banco_profundo':
                        conn.execute('VACUUM')
                    conn.commit()
                    flash('Otimização do banco concluída com sucesso.', 'success')
                except Exception as e:
                    conn.rollback()
                    _log.error('[config] otimização banco: %s', e)
                    flash('Não foi possível concluir a otimização do banco.', 'warning')
                return redirect(url_for('config.config'))
            # ── IA (Assistente) ───────────────────────────────────────────────
            ai_provider = (request.form.get("ai_provider") or "off").strip().lower()
            if ai_provider not in ("off", "openai", "gemini", "local", "anthropic"):
                ai_provider = "off"
            ai_scope = (request.form.get("ai_scope") or "aggregates").strip().lower()
            if ai_scope not in ("aggregates", "transactions_last_30", "transactions_last_90"):
                ai_scope = "aggregates"
            ai_model = (request.form.get("ai_model") or "").strip()
            if len(ai_model) > 80:
                ai_model = ai_model[:80]

            conn.execute(
                "UPDATE configuracoes SET reserva_meses=?, incluir_pendentes_orcamento=?, alerta_vencimentos_dias=?, alerta_orcamento_pct=?, alerta_limite_cartao_pct=?, importar_auto_criar=?, importar_inverter_sinal=?, importar_cartao_pendente=?, ai_habilitada=?, ai_provider=?, ai_model=?, ai_scope=?, tema_cor=?, notif_semanal=?, moeda_padrao=? WHERE usuario_id=?",
                (
                    _safe_int(request.form.get("reserva_meses") or cfg.get("reserva_meses", 6), 6, min_value=1, max_value=36),
                    1 if request.form.get("incluir_pendentes_orcamento") else 0,
                    _safe_int(request.form.get("alerta_vencimentos_dias") or cfg.get("alerta_vencimentos_dias", 7), 7, min_value=1, max_value=60),
                    _safe_int(request.form.get("alerta_orcamento_pct") or cfg.get("alerta_orcamento_pct", 90), 90, min_value=1, max_value=200),
                    _safe_int(request.form.get("alerta_limite_cartao_pct") or cfg.get("alerta_limite_cartao_pct", 85), 85, min_value=1, max_value=200),
                    1 if request.form.get("importar_auto_criar") else 0,
                    1 if request.form.get("importar_inverter_sinal") else 0,
                    1 if request.form.get("importar_cartao_pendente") else 0,
                    1 if request.form.get("ai_habilitada") else 0,
                    ai_provider,
                    ai_model,
                    ai_scope,
                    (request.form.get("tema_cor") or cfg.get("tema_cor", "coral")).strip()[:20],
                    1 if request.form.get("notif_semanal") else 0,
                    (request.form.get("moeda_padrao") or cfg.get("moeda_padrao", "BRL")).strip()[:3].upper(),
                    uid
                )
            )
            conn.commit()
            from flask import session as _sess
            _sess.pop(f"tema_cor_{uid}", None)
            flash("Configurações salvas!", "success")
            return redirect(url_for("config.config"))

        m1 = (date.today().replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
        last3 = [m1, _add_months(m1 + "-01", -1)[:7], _add_months(m1 + "-01", -2)[:7]]
        
        # FIX CALC-001: Usa a mesma inteligência do dashboard para data base
        date_expr = "COALESCE(data_pagamento, data_competencia)"
        rows = conn.execute(f"SELECT strftime('%Y-%m', {date_expr}) AS ym, COALESCE(SUM(valor),0) AS total FROM lancamentos WHERE usuario_id = ? AND valor < 0 AND COALESCE(realizado,'SIM') = 'SIM' AND strftime('%Y-%m', {date_expr}) IN (?, ?, ?) GROUP BY ym", (uid, last3[0], last3[1], last3[2])).fetchall()
        media = sum(abs(_centavos_to_reais(r["total"], 0.0)) for r in rows) / 3.0 if rows else 0.0
        alvo = media * int(cfg.get("reserva_meses", 6))
        atual = _centavos_to_reais(conn.execute("SELECT COALESCE(SUM(COALESCE(acumulado,0)),0) AS total FROM patrimonio WHERE usuario_id = ? AND (lower(tipo) IN ('reserva','projeto') OR lower(descricao) LIKE '%reserva%')", (uid,)).fetchone()["total"], 0.0)

        casa = conn.execute(
            "SELECT ca.id, ca.nome, ca.codigo FROM casas ca JOIN usuarios u ON u.casa_id = ca.id WHERE u.id = ?",
            (uid,)
        ).fetchone()
        membros = []
        if casa:
            membros = conn.execute("SELECT nome, email FROM usuarios WHERE casa_id = ? ORDER BY nome", (casa["id"],)).fetchall()

        db_perf = _compute_db_perf(conn)
        return render_template("config.html", cfg=cfg, media_despesas=media, reserva_alvo=alvo, reserva_atual=atual, reserva_pct=(atual/alvo*100.0) if alvo > 0 else 0.0, app_version=APP_VERSION, casa=(dict(casa) if casa else None), membros=[dict(m) for m in membros], db_perf=db_perf)


@bp.route("/regras", methods=["GET", "POST"])
@login_required
def regras():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        if request.method == "POST":
            acao = (request.form.get("acao") or "add").strip()
            if acao == "add":
                padrao = (request.form.get("padrao") or "").strip()
                if not padrao:
                    flash("Informe o padrão da regra.", "warning")
                    return redirect(url_for("config.regras"))
                id_cat_raw = request.form.get("id_categoria") or None
                sub_raw = request.form.get("id_subcategoria") or None
                id_cat, sub_id = _validar_categoria_subcategoria(conn, uid, id_cat_raw, sub_raw)

                operador = (request.form.get("operador") or "contains").strip()
                if operador == "regex":
                    if len(padrao) > 200:
                        flash("Regex muito longa (máx. 200 caracteres).", "warning")
                        return redirect(url_for("config.regras"))
                    try:
                        regex.compile(padrao, flags=regex.IGNORECASE)
                    except Exception:
                        _log.warning('[config] Erro silencioso em: regex.compile(padrao, flags=regex.IGNORECASE)')
                        flash("Regex inválida. Revise o padrão.", "warning")
                        return redirect(url_for("config.regras"))

                conn.execute(
                    "INSERT INTO regras_categorizacao (usuario_id, prioridade, campo, operador, padrao, id_categoria, id_subcategoria, ativo) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        uid,
                        _safe_int(request.form.get("prioridade") or 100, 100),
                        (request.form.get("campo") or "descricao").strip(),
                        operador,
                        padrao,
                        id_cat,
                        sub_id,
                        1 if request.form.get("ativo") else 0,
                    ),
                )
                flash("Regra criada!", "success")
            elif acao == "delete":
                conn.execute("DELETE FROM regras_categorizacao WHERE id = ? AND usuario_id = ?", (_safe_int(request.form.get("id") or 0, 0), uid))
                flash("Regra removida.", "info")
            conn.commit()
            return redirect(url_for("config.regras"))
        
        regras_rows = conn.execute("SELECT * FROM regras_categorizacao WHERE usuario_id = ? ORDER BY prioridade ASC, id ASC", (uid,)).fetchall()
        categorias = conn.execute("SELECT id, nome, tipo FROM categorias WHERE (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 ORDER BY tipo, nome", (uid,)).fetchall()
        
        return render_template("regras.html", regras=[dict(r) for r in regras_rows], categorias=[dict(c) for c in categorias], app_version=APP_VERSION)


# ── NOVO v21: API para reordenar regras via Drag-and-Drop ──────────────────
@bp.route("/api/regras/reordenar", methods=["POST"])
@login_required
def api_reordenar_regras():
    """Recebe nova ordem das regras e atualiza prioridades no banco."""
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    ordens = data.get("ordens", [])
    if not ordens:
        return jsonify({"ok": False, "error": "ordens obrigatório"}), 400
    with get_db_connection() as conn:
        for item in ordens:
            try:
                rid = int(item["id"])
                pri = int(item["prioridade"])
                conn.execute(
                    "UPDATE regras_categorizacao SET prioridade = ? WHERE id = ? AND usuario_id = ?",
                    (pri, rid, uid)
                )
            except (KeyError, ValueError, TypeError):
                _log.warning('[config] Erro silencioso em: )')
                continue
        conn.commit()
    return jsonify({"ok": True, "updated": len(ordens)})