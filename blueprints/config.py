from __future__ import annotations

import logging
_log = logging.getLogger(__name__)

from datetime import datetime, date, timedelta

import regex

from flask import Blueprint, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection, _ensure_user_config, diagnostico_banco, otimizar_banco_sqlite
from settings import APP_VERSION
from common import _visao_where, _fetch_categorias_com_subs, _validar_categoria_subcategoria
from services import _parse_centavos, _centavos_to_reais, _add_months, _apply_regras, _sugerir_categoria_por_historico, _normalizar_valor_por_categoria

bp = Blueprint("config", __name__)

def _upsert_implantacao(
    conn,
    uid: int,
    *,
    data_base: str | None = None,
    conta_principal_id: int | None = None,
    etapa_contas_concluida: int | None = None,
    etapa_cartoes_concluida: int | None = None,
    etapa_recorrencias_concluida: int | None = None,
) -> None:
    row = conn.execute("SELECT usuario_id FROM implantacao_inicial WHERE usuario_id = ?", (uid,)).fetchone()
    if not row:
        conn.execute(
            "INSERT INTO implantacao_inicial (usuario_id, data_base, conta_principal_id, etapa_contas_concluida, etapa_cartoes_concluida, etapa_recorrencias_concluida) VALUES (?, ?, ?, ?, ?, ?)",
            (uid, data_base, conta_principal_id, int(etapa_contas_concluida or 0), int(etapa_cartoes_concluida or 0), int(etapa_recorrencias_concluida or 0)),
        )
        return
    sets = ["updated_at = datetime('now')"]
    params: list = []
    if data_base is not None:
        sets.append("data_base = ?")
        params.append(data_base)
    if conta_principal_id is not None:
        sets.append("conta_principal_id = ?")
        params.append(conta_principal_id)
    if etapa_contas_concluida is not None:
        sets.append("etapa_contas_concluida = ?")
        params.append(int(etapa_contas_concluida))
    if etapa_cartoes_concluida is not None:
        sets.append("etapa_cartoes_concluida = ?")
        params.append(int(etapa_cartoes_concluida))
    if etapa_recorrencias_concluida is not None:
        sets.append("etapa_recorrencias_concluida = ?")
        params.append(int(etapa_recorrencias_concluida))
    params.append(uid)
    conn.execute(f"UPDATE implantacao_inicial SET {', '.join(sets)} WHERE usuario_id = ?", params)


def _proxima_execucao_implantacao(data_base: str, dia_vencimento: int, frequencia: str = "mensal", dia_semana: int | None = None, mes_vencimento: int | None = None) -> str:
    try:
        base = datetime.strptime(data_base, "%Y-%m-%d").date()
    except Exception:
        base = date.today()
    freq = (frequencia or "mensal").strip().lower()
    try:
        if freq == "semanal":
            ds = int(dia_semana if dia_semana is not None else base.weekday())
            delta = (ds - base.weekday()) % 7
            prox = base if delta == 0 else base + timedelta(days=delta)
        elif freq == "anual":
            mv = int(mes_vencimento or base.month)
            ano = base.year
            max_day = __import__('calendar').monthrange(ano, mv)[1]
            prox = date(ano, mv, min(int(dia_vencimento or 1), max_day))
            if prox < base:
                ano += 1
                max_day = __import__('calendar').monthrange(ano, mv)[1]
                prox = date(ano, mv, min(int(dia_vencimento or 1), max_day))
        else:
            ano = base.year
            mes = base.month
            max_day = __import__('calendar').monthrange(ano, mes)[1]
            prox = date(ano, mes, min(int(dia_vencimento or 1), max_day))
            if prox < base:
                if mes == 12:
                    ano += 1
                    mes = 1
                else:
                    mes += 1
                max_day = __import__('calendar').monthrange(ano, mes)[1]
                prox = date(ano, mes, min(int(dia_vencimento or 1), max_day))
        return prox.isoformat()
    except Exception:
        return ""


@bp.route("/implantacao-inicial", methods=["GET", "POST"])
@login_required
def implantacao_inicial():
    uid = int(current_user.id)
    hoje = date.today().isoformat()
    with get_db_connection() as conn:
        if request.method == "POST":
            acao = (request.form.get("acao") or "").strip()
            try:
                if acao == "salvar_data_base":
                    data_base = (request.form.get("data_base") or "").strip()
                    try:
                        data_base = datetime.strptime(data_base, "%Y-%m-%d").strftime("%Y-%m-%d")
                    except Exception:
                        flash("Informe uma data-base válida no formato AAAA-MM-DD.", "warning")
                        return redirect(url_for("config.implantacao_inicial"))
                    _upsert_implantacao(conn, uid, data_base=data_base)
                    conn.commit()
                    flash("Data-base da implantação salva com sucesso.", "success")
                    return redirect(url_for("config.implantacao_inicial"))

                if acao == "salvar_conta_inicial":
                    data_base = (request.form.get("data_base") or "").strip() or hoje
                    try:
                        data_base = datetime.strptime(data_base, "%Y-%m-%d").strftime("%Y-%m-%d")
                    except Exception:
                        flash("Defina uma data-base válida antes de sincronizar saldos.", "warning")
                        return redirect(url_for("config.implantacao_inicial"))

                    conta_id_raw = (request.form.get("conta_id") or "").strip()
                    nome_nova = (request.form.get("nome_nova_conta") or "").strip()
                    saldo_atual = _parse_centavos(request.form.get("saldo_atual"))
                    principal = 1 if request.form.get("conta_principal") else 0

                    conta_id = None
                    if conta_id_raw:
                        try:
                            conta_id = int(conta_id_raw)
                        except Exception:
                            conta_id = None
                    if conta_id:
                        conta = conn.execute("SELECT id, nome FROM contas WHERE id = ? AND usuario_id = ?", (conta_id, uid)).fetchone()
                        if not conta:
                            flash("Conta selecionada não encontrada.", "warning")
                            return redirect(url_for("config.implantacao_inicial"))
                    else:
                        if not nome_nova:
                            flash("Informe o nome da conta ou selecione uma conta existente.", "warning")
                            return redirect(url_for("config.implantacao_inicial"))
                        existente = conn.execute("SELECT id FROM contas WHERE lower(nome) = ? AND usuario_id = ?", (nome_nova.lower(), uid)).fetchone()
                        if existente:
                            conta_id = int(existente["id"])
                        else:
                            cur = conn.execute(
                                "INSERT INTO contas (nome, saldo_inicial, saldo_atual, usuario_id) VALUES (?, ?, ?, ?)",
                                (nome_nova, saldo_atual, saldo_atual, uid),
                            )
                            conta_id = int(cur.lastrowid)

                    conn.execute(
                        "UPDATE contas SET saldo_inicial = ?, saldo_atual = ? WHERE id = ? AND usuario_id = ?",
                        (saldo_atual, saldo_atual, conta_id, uid),
                    )
                    conn.execute(
                        "INSERT INTO implantacao_contas_snapshot (usuario_id, conta_id, data_base, saldo_inicial, saldo_disponivel) VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT(usuario_id, conta_id, data_base) DO UPDATE SET saldo_inicial = excluded.saldo_inicial, saldo_disponivel = excluded.saldo_disponivel",
                        (uid, conta_id, data_base, saldo_atual, saldo_atual),
                    )
                    total_sync = conn.execute("SELECT COUNT(*) AS c FROM implantacao_contas_snapshot WHERE usuario_id = ? AND data_base = ?", (uid, data_base)).fetchone()["c"]
                    _upsert_implantacao(conn, uid, data_base=data_base, conta_principal_id=conta_id if principal else None, etapa_contas_concluida=1 if int(total_sync or 0) > 0 else 0)
                    conn.commit()
                    flash("Conta sincronizada na implantação inicial.", "success")
                    return redirect(url_for("config.implantacao_inicial"))

                if acao == "salvar_cartao_inicial":
                    data_base = (request.form.get("data_base") or "").strip() or hoje
                    try:
                        data_base = datetime.strptime(data_base, "%Y-%m-%d").strftime("%Y-%m-%d")
                    except Exception:
                        flash("Defina uma data-base válida antes de sincronizar cartões.", "warning")
                        return redirect(url_for("config.implantacao_inicial"))

                    cartao_id_raw = (request.form.get("cartao_id") or "").strip()
                    nome_novo = (request.form.get("nome_novo_cartao") or "").strip()
                    conta_pagamento_raw = (request.form.get("id_conta_pagamento") or "").strip()
                    limite_total_raw = (request.form.get("limite_total") or "").strip()
                    limite_utilizado_raw = (request.form.get("limite_utilizado") or "").strip()
                    fatura_aberta_raw = (request.form.get("fatura_aberta") or "").strip()
                    mes_fatura_aberta = (request.form.get("mes_fatura_aberta") or "").strip() or data_base[:7]

                    try:
                        dia_fechamento = max(1, min(int(request.form.get("dia_fechamento") or 1), 28))
                    except Exception:
                        dia_fechamento = 1
                    try:
                        dia_vencimento = max(1, min(int(request.form.get("dia_vencimento") or 10), 28))
                    except Exception:
                        dia_vencimento = 10

                    cartao_id = int(cartao_id_raw) if cartao_id_raw.isdigit() else None
                    conta_pagamento_id = int(conta_pagamento_raw) if conta_pagamento_raw.isdigit() else None
                    cartao_existente = None
                    if cartao_id:
                        cartao_existente = conn.execute("SELECT * FROM cartoes WHERE id = ? AND usuario_id = ?", (cartao_id, uid)).fetchone()
                        if not cartao_existente:
                            flash("Cartão selecionado não encontrado.", "warning")
                            return redirect(url_for("config.implantacao_inicial"))
                        if conta_pagamento_id is None:
                            conta_pagamento_id = int(cartao_existente["id_conta"] or 0)
                    elif not nome_novo:
                        flash("Informe o nome do cartão ou selecione um cartão existente.", "warning")
                        return redirect(url_for("config.implantacao_inicial"))

                    if not conta_pagamento_id or not conn.execute("SELECT 1 FROM contas WHERE id = ? AND usuario_id = ?", (conta_pagamento_id, uid)).fetchone():
                        flash("Selecione uma conta válida para pagamento da fatura.", "warning")
                        return redirect(url_for("config.implantacao_inicial"))

                    limite_total = _parse_centavos(limite_total_raw) if limite_total_raw else int(cartao_existente["limite"] or 0) if cartao_existente else 0
                    limite_utilizado = _parse_centavos(limite_utilizado_raw) if limite_utilizado_raw else 0
                    fatura_aberta = _parse_centavos(fatura_aberta_raw) if fatura_aberta_raw else 0
                    if limite_total > 0 and limite_utilizado > limite_total:
                        flash("O limite utilizado não pode ser maior que o limite total do cartão.", "warning")
                        return redirect(url_for("config.implantacao_inicial"))
                    limite_disponivel = max(0, limite_total - limite_utilizado)

                    if cartao_existente:
                        conn.execute(
                            "UPDATE cartoes SET nome = ?, limite = ?, dia_fechamento = ?, dia_vencimento = ?, id_conta = ? WHERE id = ? AND usuario_id = ?",
                            (nome_novo or cartao_existente["nome"], limite_total, dia_fechamento or int(cartao_existente["dia_fechamento"] or 1), dia_vencimento or int(cartao_existente["dia_vencimento"] or 10), conta_pagamento_id, int(cartao_existente["id"]), uid),
                        )
                        cartao_id = int(cartao_existente["id"])
                    else:
                        duplicado = conn.execute("SELECT id FROM cartoes WHERE lower(nome) = ? AND usuario_id = ?", (nome_novo.lower(), uid)).fetchone()
                        if duplicado:
                            cartao_id = int(duplicado["id"])
                            conn.execute(
                                "UPDATE cartoes SET limite = ?, dia_fechamento = ?, dia_vencimento = ?, id_conta = ? WHERE id = ? AND usuario_id = ?",
                                (limite_total, dia_fechamento, dia_vencimento, conta_pagamento_id, cartao_id, uid),
                            )
                        else:
                            cur = conn.execute(
                                "INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id) VALUES (?, ?, ?, ?, ?, ?)",
                                (nome_novo, limite_total, dia_fechamento, dia_vencimento, conta_pagamento_id, uid),
                            )
                            cartao_id = int(cur.lastrowid)

                    conn.execute(
                        "INSERT INTO implantacao_cartoes_snapshot (usuario_id, cartao_id, data_base, limite_total, limite_utilizado, limite_disponivel, fatura_aberta, mes_fatura_aberta) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(usuario_id, cartao_id, data_base) DO UPDATE SET limite_total = excluded.limite_total, limite_utilizado = excluded.limite_utilizado, limite_disponivel = excluded.limite_disponivel, fatura_aberta = excluded.fatura_aberta, mes_fatura_aberta = excluded.mes_fatura_aberta",
                        (uid, cartao_id, data_base, limite_total, limite_utilizado, limite_disponivel, fatura_aberta, mes_fatura_aberta),
                    )
                    total_cards = conn.execute("SELECT COUNT(*) AS c FROM implantacao_cartoes_snapshot WHERE usuario_id = ? AND data_base = ?", (uid, data_base)).fetchone()["c"]
                    _upsert_implantacao(conn, uid, data_base=data_base, etapa_cartoes_concluida=1 if int(total_cards or 0) > 0 else 0)
                    conn.commit()
                    flash("Cartão e posição inicial sincronizados na implantação.", "success")
                    return redirect(url_for("config.implantacao_inicial"))

                if acao == "salvar_recorrente_inicial":
                    data_base = (request.form.get("data_base") or "").strip() or hoje
                    try:
                        data_base = datetime.strptime(data_base, "%Y-%m-%d").strftime("%Y-%m-%d")
                    except Exception:
                        flash("Defina uma data-base válida antes de sincronizar recorrências.", "warning")
                        return redirect(url_for("config.implantacao_inicial"))

                    recorrente_id_raw = (request.form.get("recorrente_id") or "").strip()
                    descricao = (request.form.get("descricao_recorrente") or "").strip()
                    valor_raw = (request.form.get("valor_recorrente") or "").strip()
                    frequencia_raw = (request.form.get("frequencia") or "").strip().lower()
                    dia_vencimento_raw = (request.form.get("dia_vencimento_recorrente") or "").strip()
                    dia_semana_raw = (request.form.get("dia_semana") or "").strip()
                    mes_vencimento_raw = (request.form.get("mes_vencimento") or "").strip()
                    dia_semana = int(dia_semana_raw) if dia_semana_raw.isdigit() else None
                    mes_vencimento = int(mes_vencimento_raw) if mes_vencimento_raw.isdigit() else None
                    status_mes = (request.form.get("status_mes") or "pendente").strip().lower()
                    if status_mes not in {"pendente", "pago", "pausado"}:
                        status_mes = "pendente"
                    competencia_ym = (request.form.get("competencia_ym") or data_base[:7]).strip()
                    meio_pagamento = (request.form.get("meio_pagamento_recorrente") or "").strip()
                    debito_automatico = 1 if request.form.get("debito_automatico") else 0

                    recorrente_id = int(recorrente_id_raw) if recorrente_id_raw.isdigit() else None
                    rec_existente = None
                    if recorrente_id:
                        rec_existente = conn.execute("SELECT * FROM recorrentes WHERE id = ? AND usuario_id = ?", (recorrente_id, uid)).fetchone()
                        if not rec_existente:
                            flash("Recorrência selecionada não encontrada.", "warning")
                            return redirect(url_for("config.implantacao_inicial"))
                        if not descricao:
                            descricao = rec_existente["descricao"]
                        if not valor_raw:
                            valor_cent = int(rec_existente["valor"] or 0)
                        else:
                            valor_cent = _parse_centavos(valor_raw)
                        if not meio_pagamento:
                            meio_pagamento = rec_existente["meio_pagamento"]
                        frequencia = frequencia_raw if frequencia_raw in {"mensal", "semanal", "anual"} else (rec_existente["frequencia"] or "mensal")
                        try:
                            dia_vencimento = max(1, min(int(dia_vencimento_raw or rec_existente["dia_vencimento"] or 1), 31))
                        except Exception:
                            dia_vencimento = int(rec_existente["dia_vencimento"] or 1)
                        dia_semana = int(dia_semana_raw) if dia_semana_raw.isdigit() else (int(rec_existente["dia_semana"]) if rec_existente["dia_semana"] is not None else None)
                        mes_vencimento = int(mes_vencimento_raw) if mes_vencimento_raw.isdigit() else (int(rec_existente["mes_vencimento"]) if rec_existente["mes_vencimento"] is not None else None)
                        if not request.form.get("debito_automatico") and int(rec_existente["debito_automatico"] or 0) == 1:
                            debito_automatico = 1
                    else:
                        if not descricao:
                            flash("Informe a descrição da recorrência ou selecione uma existente.", "warning")
                            return redirect(url_for("config.implantacao_inicial"))
                        valor_cent = _parse_centavos(valor_raw)
                        frequencia = frequencia_raw if frequencia_raw in {"mensal", "semanal", "anual"} else "mensal"
                        try:
                            dia_vencimento = max(1, min(int(dia_vencimento_raw or 1), 31))
                        except Exception:
                            dia_vencimento = 1
                        dia_semana = int(dia_semana_raw) if dia_semana_raw.isdigit() else None
                        mes_vencimento = int(mes_vencimento_raw) if mes_vencimento_raw.isdigit() else None

                    if meio_pagamento not in {"dinheiro", "pix"} and not (meio_pagamento.startswith("conta_") or meio_pagamento.startswith("cartao_") or meio_pagamento.startswith("pix_")):
                        flash("Selecione uma origem financeira válida para a recorrência.", "warning")
                        return redirect(url_for("config.implantacao_inicial"))

                    cat_raw = request.form.get("id_categoria") if request.form.get("id_categoria") not in (None, '') else (rec_existente["id_categoria"] if rec_existente else None)
                    sub_raw = request.form.get("id_subcategoria") if request.form.get("id_subcategoria") not in (None, '') else (rec_existente["id_subcategoria"] if rec_existente else None)
                    id_categoria, id_subcategoria = _validar_categoria_subcategoria(conn, uid, cat_raw, sub_raw)
                    valor_cent = _normalizar_valor_por_categoria(conn, id_categoria, valor_cent)

                    if rec_existente:
                        conn.execute(
                            "UPDATE recorrentes SET descricao = ?, valor = ?, dia_vencimento = ?, meio_pagamento = ?, id_categoria = ?, id_subcategoria = ?, debito_automatico = ?, frequencia = ?, dia_semana = ?, mes_vencimento = ?, ativo = 1 WHERE id = ? AND usuario_id = ?",
                            (descricao, valor_cent, dia_vencimento or int(rec_existente["dia_vencimento"] or 1), meio_pagamento, id_categoria, id_subcategoria, debito_automatico, frequencia, dia_semana, mes_vencimento, int(rec_existente["id"]), uid),
                        )
                        recorrente_id = int(rec_existente["id"])
                    else:
                        cur = conn.execute(
                            "INSERT INTO recorrentes (usuario_id, descricao, valor, dia_vencimento, meio_pagamento, id_categoria, id_subcategoria, ativo, debito_automatico, frequencia, dia_semana, mes_vencimento) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)",
                            (uid, descricao, valor_cent, dia_vencimento, meio_pagamento, id_categoria, id_subcategoria, debito_automatico, frequencia, dia_semana, mes_vencimento),
                        )
                        recorrente_id = int(cur.lastrowid)

                    proxima_execucao = _proxima_execucao_implantacao(data_base, dia_vencimento, frequencia, dia_semana, mes_vencimento)
                    conn.execute(
                        "INSERT INTO implantacao_recorrentes_snapshot (usuario_id, recorrente_id, data_base, competencia_ym, status_mes, proxima_execucao) VALUES (?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(usuario_id, recorrente_id, data_base) DO UPDATE SET competencia_ym = excluded.competencia_ym, status_mes = excluded.status_mes, proxima_execucao = excluded.proxima_execucao",
                        (uid, recorrente_id, data_base, competencia_ym, status_mes, proxima_execucao),
                    )
                    total_rec = conn.execute("SELECT COUNT(*) AS c FROM implantacao_recorrentes_snapshot WHERE usuario_id = ? AND data_base = ?", (uid, data_base)).fetchone()["c"]
                    _upsert_implantacao(conn, uid, data_base=data_base, etapa_recorrencias_concluida=1 if int(total_rec or 0) > 0 else 0)
                    conn.commit()
                    flash("Recorrência em andamento sincronizada na implantação.", "success")
                    return redirect(url_for("config.implantacao_inicial"))
            except Exception as e:
                _log.exception("[implantacao] Falha ao processar ação %s: %s", acao, e)
                flash("Não foi possível salvar a implantação inicial agora. Verifique os logs do sistema.", "danger")
                return redirect(url_for("config.implantacao_inicial"))

        row = conn.execute("SELECT * FROM implantacao_inicial WHERE usuario_id = ?", (uid,)).fetchone()
        data_base = (row["data_base"] if row and row["data_base"] else hoje)
        contas = [dict(c) for c in conn.execute("SELECT * FROM contas WHERE usuario_id = ? ORDER BY nome", (uid,)).fetchall()]
        for c in contas:
            c["saldo_inicial"] = _centavos_to_reais(c.get("saldo_inicial"), 0.0)
            c["saldo_atual"] = _centavos_to_reais(c.get("saldo_atual"), 0.0)

        cartoes = [dict(c) for c in conn.execute("SELECT c.*, ct.nome AS conta_nome FROM cartoes c LEFT JOIN contas ct ON ct.id = c.id_conta WHERE c.usuario_id = ? ORDER BY c.nome", (uid,)).fetchall()]
        for c in cartoes:
            c["limite"] = _centavos_to_reais(c.get("limite"), 0.0)

        categorias = _fetch_categorias_com_subs(conn, uid)
        recorrentes_existentes = [dict(r) for r in conn.execute("SELECT id, descricao, valor FROM recorrentes WHERE usuario_id = ? ORDER BY descricao", (uid,)).fetchall()]
        for r in recorrentes_existentes:
            r['valor'] = _centavos_to_reais(r.get('valor'), 0.0)

        snapshots = [dict(r) for r in conn.execute(
            "SELECT s.*, c.nome AS conta_nome FROM implantacao_contas_snapshot s JOIN contas c ON c.id = s.conta_id WHERE s.usuario_id = ? AND s.data_base = ? ORDER BY c.nome",
            (uid, data_base),
        ).fetchall()]
        for s in snapshots:
            s["saldo_inicial"] = _centavos_to_reais(s.get("saldo_inicial"), 0.0)
            s["saldo_disponivel"] = _centavos_to_reais(s.get("saldo_disponivel"), 0.0)

        cartao_snapshots = [dict(r) for r in conn.execute(
            "SELECT s.*, c.nome AS cartao_nome, c.id_conta, ct.nome AS conta_nome FROM implantacao_cartoes_snapshot s JOIN cartoes c ON c.id = s.cartao_id LEFT JOIN contas ct ON ct.id = c.id_conta WHERE s.usuario_id = ? AND s.data_base = ? ORDER BY c.nome",
            (uid, data_base),
        ).fetchall()]
        for s in cartao_snapshots:
            s["limite_total"] = _centavos_to_reais(s.get("limite_total"), 0.0)
            s["limite_utilizado"] = _centavos_to_reais(s.get("limite_utilizado"), 0.0)
            s["limite_disponivel"] = _centavos_to_reais(s.get("limite_disponivel"), 0.0)
            s["fatura_aberta"] = _centavos_to_reais(s.get("fatura_aberta"), 0.0)
            limite_total = float(s.get("limite_total") or 0.0)
            limite_utilizado = float(s.get("limite_utilizado") or 0.0)
            s["pct_uso"] = round((limite_utilizado / limite_total) * 100.0, 1) if limite_total > 0 else 0.0

        recorrente_snapshots = [dict(r) for r in conn.execute(
            "SELECT s.*, r.descricao, r.valor, r.meio_pagamento, r.dia_vencimento, r.frequencia, r.debito_automatico, c.nome AS categoria_nome, c.tipo AS categoria_tipo, sb.nome AS subcategoria_nome FROM implantacao_recorrentes_snapshot s JOIN recorrentes r ON r.id = s.recorrente_id LEFT JOIN categorias c ON c.id = r.id_categoria LEFT JOIN subcategorias sb ON sb.id = r.id_subcategoria WHERE s.usuario_id = ? AND s.data_base = ? ORDER BY r.descricao",
            (uid, data_base),
        ).fetchall()]
        for s in recorrente_snapshots:
            s["valor"] = _centavos_to_reais(s.get("valor"), 0.0)
            freq = (s.get("frequencia") or "mensal").lower().strip()
            s["frequencia_label"] = {"mensal": "Mensal", "semanal": "Semanal", "anual": "Anual"}.get(freq, "Mensal")
            mp = s.get("meio_pagamento") or ""
            if mp.startswith("conta_"):
                conta_row = conn.execute("SELECT nome FROM contas WHERE id=? AND usuario_id=?", (int(mp.split('_')[1]), uid)).fetchone()
                s["meio_label"] = f"Conta — {conta_row['nome'] if conta_row else 'Conta'}"
            elif mp.startswith("pix_"):
                conta_row = conn.execute("SELECT nome FROM contas WHERE id=? AND usuario_id=?", (int(mp.split('_')[1]), uid)).fetchone()
                s["meio_label"] = f"Pix — {conta_row['nome'] if conta_row else 'Conta'}"
            elif mp.startswith("cartao_"):
                cart_row = conn.execute("SELECT nome FROM cartoes WHERE id=? AND usuario_id=?", (int(mp.split('_')[1]), uid)).fetchone()
                s["meio_label"] = f"Cartão — {cart_row['nome'] if cart_row else 'Cartão'}"
            elif mp == "pix":
                s["meio_label"] = "Pix"
            else:
                s["meio_label"] = "Dinheiro"
            s["natureza"] = "Entrada" if (s.get("categoria_tipo") == "Receita" or float(s.get("valor") or 0) > 0) else "Saída"

        resumo = {
            "data_base": data_base,
            "contas_sincronizadas": len(snapshots),
            "saldo_total": round(sum(float(s.get("saldo_disponivel") or 0.0) for s in snapshots), 2),
            "conta_principal_id": int(row["conta_principal_id"] or 0) if row and "conta_principal_id" in row.keys() and row["conta_principal_id"] else 0,
            "etapa_contas_concluida": bool(int(row["etapa_contas_concluida"] or 0)) if row and "etapa_contas_concluida" in row.keys() else False,
            "cartoes_sincronizados": len(cartao_snapshots),
            "limite_total": round(sum(float(s.get("limite_total") or 0.0) for s in cartao_snapshots), 2),
            "limite_utilizado": round(sum(float(s.get("limite_utilizado") or 0.0) for s in cartao_snapshots), 2),
            "fatura_aberta_total": round(sum(float(s.get("fatura_aberta") or 0.0) for s in cartao_snapshots), 2),
            "etapa_cartoes_concluida": bool(int(row["etapa_cartoes_concluida"] or 0)) if row and "etapa_cartoes_concluida" in row.keys() else False,
            "recorrencias_sincronizadas": len(recorrente_snapshots),
            "recorrencias_pagas_mes": sum(1 for s in recorrente_snapshots if (s.get("status_mes") or "") == "pago"),
            "etapa_recorrencias_concluida": bool(int(row["etapa_recorrencias_concluida"] or 0)) if row and "etapa_recorrencias_concluida" in row.keys() else False,
        }
        alertas = []
        if conn.execute("SELECT COUNT(*) AS c FROM lancamentos WHERE usuario_id = ?", (uid,)).fetchone()["c"]:
            alertas.append("Já existem lançamentos cadastrados. Use a implantação inicial para fotografar sua posição atual e evite reclassificar isso como receita ou despesa do mês.")
        if not resumo["etapa_contas_concluida"]:
            alertas.append("Comece definindo a data-base e sincronizando pelo menos uma conta com o saldo atual real.")
        elif not resumo["etapa_cartoes_concluida"]:
            alertas.append("Agora traga os cartões já em uso, o limite utilizado e a fatura aberta atual para o sistema entender seu ponto de partida.")
        elif not resumo["etapa_recorrencias_concluida"]:
            alertas.append("Depois dos cartões, registre assinaturas e recorrências em andamento para que alertas e projeções reflitam sua vida financeira real.")

        return render_template(
            "implantacao_inicial.html",
            app_version=APP_VERSION,
            resumo=resumo,
            alertas=alertas,
            contas=contas,
            cartoes=cartoes,
            categorias=categorias,
            snapshots=snapshots,
            cartao_snapshots=cartao_snapshots,
            recorrente_snapshots=recorrente_snapshots,
            recorrentes_existentes=recorrentes_existentes,
            competencia_implantacao=data_base[:7],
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

                conn.execute(
                    "INSERT INTO subcategorias (nome, id_categoria, usuario_id) VALUES (?, ?, ?)",
                    (nome_sub, int(cat_id), uid),
                )

            else:
                flash("Ação inválida.", "warning")
                return redirect(url_for("config.categorias"))

            conn.commit()
            return redirect(url_for("config.categorias"))
        
        categorias = conn.execute("SELECT * FROM categorias WHERE (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 ORDER BY tipo, nome", (uid,)).fetchall()
        subcategorias = conn.execute("SELECT s.*, c.nome as cat_nome, c.tipo FROM subcategorias s JOIN categorias c ON s.id_categoria = c.id WHERE (s.usuario_id = ? OR s.usuario_id IS NULL) AND COALESCE(s.ativo,1)=1 ORDER BY c.nome, s.nome", (uid,)).fetchall()
        return render_template("categorias.html", categorias=[dict(c) for c in categorias], subcategorias=[dict(s) for s in subcategorias])


@bp.route("/api/subcategorias/<int:id_cat>")
@login_required
def api_subcategorias(id_cat: int):
    with get_db_connection() as conn: return jsonify([dict(s) for s in conn.execute("SELECT id, nome FROM subcategorias WHERE id_categoria = ? AND (usuario_id = ? OR usuario_id IS NULL) AND COALESCE(ativo,1)=1 ORDER BY nome", (id_cat, int(current_user.id))).fetchall()])


@bp.route("/api/fornecedores")
@login_required
def api_fornecedores():
    with get_db_connection() as conn: return jsonify([r["nome"] for r in conn.execute("SELECT DISTINCT COALESCE(cliente_fornecedor,'') AS nome FROM lancamentos WHERE usuario_id = ? AND cliente_fornecedor IS NOT NULL AND cliente_fornecedor LIKE ? ORDER BY nome LIMIT 20", (int(current_user.id), f"%{(request.args.get('q') or '').strip()}%")).fetchall() if r["nome"]])


@bp.route("/api/sugerir_categoria")
@login_required
def api_sugerir_categoria():
    """API unificada de sugestão de categoria.

    Estratégia em cascata:
    1. Tenta regras de categorização cadastradas pelo usuário (_apply_regras).
    2. Se não encontrar, usa heurística por histórico (_sugerir_categoria_por_historico).

    Resposta: {regra_id, id_categoria, id_subcategoria, nome_categoria, confianca}
    """
    uid = int(current_user.id)
    descricao  = (request.args.get("descricao")  or "").strip()
    fornecedor = (request.args.get("fornecedor") or "").strip()
    valor_str  = (request.args.get("valor")      or "0").strip()

    try:
        valor_cents = int(float(valor_str.replace(",", ".")) * 100)
    except Exception:
        _log.warning('[config] Erro silencioso em: valor_cents = int(float(valor_str.replace(,, .)) *')
        valor_cents = 0

    with get_db_connection() as conn:
        # 1ª tentativa: regras manuais
        regra_id, cat_id, sub_id = _apply_regras(conn, uid, descricao, fornecedor)

        nome_categoria = None
        confianca      = None

        if cat_id:
            # Enriquecer com nome da categoria
            row = conn.execute(
                "SELECT nome FROM categorias WHERE id = ?", (cat_id,)
            ).fetchone()
            nome_categoria = row["nome"] if row else None
            confianca      = 1.0  # regra manual = confiança máxima
        else:
            # 2ª tentativa: heurística por histórico
            sugestao = _sugerir_categoria_por_historico(conn, uid, descricao, valor_cents)
            if sugestao:
                cat_id         = sugestao.get("id_categoria")
                nome_categoria = sugestao.get("nome_categoria")
                confianca      = sugestao.get("confianca")

    return jsonify({
        "regra_id":       regra_id,
        "id_categoria":   cat_id,
        "id_subcategoria": sub_id,
        "nome_categoria": nome_categoria,
        "confianca":      confianca,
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


@bp.route("/configurar-contas", methods=["GET", "POST"])
@login_required
def index_contas():
    """Central de cadastro e gestão operacional de contas e cartões.

    Este endpoint é referenciado pelo menu principal, dashboard, tela de
    contas/cartões e pelos redirects de edição/exclusão. A ausência dele
    derrubava a renderização do dashboard com BuildError em produção.
    """
    uid = int(current_user.id)
    with get_db_connection() as conn:
        if request.method == "POST":
            tipo_form = (request.form.get("tipo_form") or "").strip().lower()
            try:
                if tipo_form == "conta":
                    nome = (request.form.get("nome") or "").strip()
                    if not nome:
                        flash("Informe o nome da instituição financeira.", "warning")
                        return redirect(url_for("config.index_contas"))
                    saldo_inicial = _parse_centavos(request.form.get("saldo_inicial"))
                    duplicada = conn.execute(
                        "SELECT id FROM contas WHERE usuario_id = ? AND lower(nome) = ?",
                        (uid, nome.lower()),
                    ).fetchone()
                    if duplicada:
                        flash("Já existe uma conta com esse nome. Edite a existente para ajustar o saldo.", "warning")
                        return redirect(url_for("config.index_contas"))
                    conn.execute(
                        "INSERT INTO contas (nome, saldo_inicial, saldo_atual, usuario_id) VALUES (?, ?, ?, ?)",
                        (nome, saldo_inicial, saldo_inicial, uid),
                    )
                    conn.commit()
                    flash("Instituição financeira cadastrada com sucesso.", "success")
                    return redirect(url_for("config.index_contas"))

                if tipo_form == "cartao":
                    nome = (request.form.get("nome_cartao") or "").strip()
                    if not nome:
                        flash("Informe o nome do cartão.", "warning")
                        return redirect(url_for("config.index_contas"))
                    limite = _parse_centavos(request.form.get("limite"))
                    try:
                        dia_fechamento = max(1, min(28, int(request.form.get("dia_fechamento") or 1)))
                        dia_vencimento = max(1, min(28, int(request.form.get("dia_vencimento") or 10)))
                        id_conta = int(request.form.get("id_conta") or 0)
                    except (TypeError, ValueError):
                        flash("Revise os dados do cartão. Fechamento, vencimento e conta precisam ser válidos.", "warning")
                        return redirect(url_for("config.index_contas"))

                    conta_ok = conn.execute(
                        "SELECT id FROM contas WHERE id = ? AND usuario_id = ?",
                        (id_conta, uid),
                    ).fetchone()
                    if not conta_ok:
                        flash("Selecione uma conta válida para liquidar a fatura do cartão.", "warning")
                        return redirect(url_for("config.index_contas"))

                    duplicado = conn.execute(
                        "SELECT id FROM cartoes WHERE usuario_id = ? AND lower(nome) = ?",
                        (uid, nome.lower()),
                    ).fetchone()
                    if duplicado:
                        flash("Já existe um cartão com esse nome. Edite o existente para ajustar limite ou datas.", "warning")
                        return redirect(url_for("config.index_contas"))

                    conn.execute(
                        "INSERT INTO cartoes (nome, limite, dia_fechamento, dia_vencimento, id_conta, usuario_id) VALUES (?, ?, ?, ?, ?, ?)",
                        (nome, limite, dia_fechamento, dia_vencimento, id_conta, uid),
                    )
                    conn.commit()
                    flash("Cartão cadastrado com sucesso.", "success")
                    return redirect(url_for("config.index_contas"))

                flash("Ação inválida para esta tela.", "warning")
                return redirect(url_for("config.index_contas"))
            except Exception as e:
                _log.exception("[config.index_contas] Falha ao processar formulário %s: %s", tipo_form, e)
                flash("Não foi possível salvar agora. Verifique os logs do sistema e tente novamente.", "danger")
                return redirect(url_for("config.index_contas"))

        contas = [dict(c) for c in conn.execute(
            "SELECT * FROM contas WHERE usuario_id = ? ORDER BY nome",
            (uid,),
        ).fetchall()]
        for conta in contas:
            conta["saldo_inicial"] = _centavos_to_reais(conta.get("saldo_inicial"), 0.0)
            conta["saldo_atual"] = _centavos_to_reais(conta.get("saldo_atual"), 0.0)

        cartoes = [dict(c) for c in conn.execute(
            "SELECT c.*, ct.nome AS conta_nome FROM cartoes c LEFT JOIN contas ct ON ct.id = c.id_conta WHERE c.usuario_id = ? ORDER BY c.nome",
            (uid,),
        ).fetchall()]
        for cartao in cartoes:
            cartao["limite"] = _centavos_to_reais(cartao.get("limite"), 0.0)

        return render_template(
            "index.html",
            contas=contas,
            cartoes=cartoes,
            app_version=APP_VERSION,
        )


@bp.route("/config", methods=["GET", "POST"])
@login_required
def config():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        cfg = _ensure_user_config(conn, uid)
        if request.method == "POST":
            acao_config = (request.form.get("acao") or "salvar").strip().lower()
            if acao_config in {"otimizar_banco", "otimizar_banco_profundo"}:
                info = otimizar_banco_sqlite(conn, profundo=(acao_config == "otimizar_banco_profundo"))
                conn.commit()
                quick = info.get("quick_check") or "ok"
                if quick != "ok":
                    flash(f"Manutenção executada, mas o quick_check retornou: {quick}. Verifique os logs.", "warning")
                else:
                    modo = "profunda" if info.get("profundo") else "rápida"
                    flash(f"Otimização {modo} concluída com sucesso.", "success")
                return redirect(url_for("config.config"))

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
                    max(1, min(36, int(request.form.get("reserva_meses") or cfg.get("reserva_meses", 6)))),
                    1 if request.form.get("incluir_pendentes_orcamento") else 0,
                    max(1, min(60, int(request.form.get("alerta_vencimentos_dias") or cfg.get("alerta_vencimentos_dias", 7)))),
                    max(1, min(200, int(request.form.get("alerta_orcamento_pct") or cfg.get("alerta_orcamento_pct", 90)))),
                    max(1, min(200, int(request.form.get("alerta_limite_cartao_pct") or cfg.get("alerta_limite_cartao_pct", 85)))),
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

        db_perf = diagnostico_banco(conn)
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
                        int(request.form.get("prioridade") or 100),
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
                conn.execute("DELETE FROM regras_categorizacao WHERE id = ? AND usuario_id = ?", (int(request.form.get("id") or 0), uid))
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