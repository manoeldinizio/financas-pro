"""
blueprints/consorcio.py
Controle de consórcios — integração completa:
  • Pagamento de parcela → lança despesa automaticamente nos lançamentos
  • Contemplação         → lança entrada de patrimônio / bem adquirido
  • Lance (bid)          → lança saída imediata nos lançamentos
  • Recorrência          → cria recorrente mensal ao cadastrar
"""
from __future__ import annotations

import logging
_log = logging.getLogger(__name__)

from datetime import date
from typing import Any, Dict, Optional

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection, ensure_defensive_schema_compatibility
from settings import APP_VERSION
from services import _parse_centavos, _centavos_to_reais, _parse_float
from common import _inserir_lancamento, _lancamentos_sql_ctx, _fetch_categorias_visiveis
from implantacao_snapshots import table_cols

bp = Blueprint("consorcio", __name__)


def _normalizar_status(status: str | None) -> str:
    raw = str(status or "EM_ANDAMENTO").strip().upper()
    validos = {"EM_ANDAMENTO", "PAUSADO", "QUITADO"}
    return raw if raw in validos else "EM_ANDAMENTO"


def _label_status(status: str) -> str:
    return {"EM_ANDAMENTO": "Em andamento", "PAUSADO": "Pausado", "QUITADO": "Quitado"}.get(_normalizar_status(status), "Em andamento")


def _ensure_table(conn) -> None:
    ensure_defensive_schema_compatibility(conn)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS consorcios (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            usuario_id        INTEGER NOT NULL,
            nome              TEXT    NOT NULL,
            valor_credito     INTEGER NOT NULL DEFAULT 0,
            parcela_valor     INTEGER NOT NULL DEFAULT 0,
            total_parcelas    INTEGER NOT NULL DEFAULT 1,
            taxa_adm_pct      REAL    NOT NULL DEFAULT 0,
            data_inicio       TEXT    NOT NULL,
            id_categoria      INTEGER,
            id_conta          INTEGER,
            parcela_atual     INTEGER NOT NULL DEFAULT 0,
            contemplado       INTEGER NOT NULL DEFAULT 0,
            data_contemplacao TEXT,
            lance_valor       INTEGER NOT NULL DEFAULT 0,
            id_recorrente     INTEGER,
            ativo             INTEGER NOT NULL DEFAULT 1,
            created_at        TEXT    NOT NULL DEFAULT (datetime('now'))
        )
    """)
    for col, typedef in [
        ("id_conta", "INTEGER"),
        ("id_recorrente", "INTEGER"),
        ("id_patrimonio_projeto", "INTEGER"),
        ("id_patrimonio_bem", "INTEGER"),
        ("status", "TEXT NOT NULL DEFAULT 'EM_ANDAMENTO'"),
    ]:
        try:
            cols = table_cols(conn, 'consorcios', contexto='consorcio:ensure_table')
            if col not in cols:
                conn.execute(f"ALTER TABLE consorcios ADD COLUMN {col} {typedef}")
        except Exception:
            pass
    try:
        conn.execute("UPDATE consorcios SET status='EM_ANDAMENTO' WHERE status IS NULL OR TRIM(status)=''")
    except Exception:
        pass
    conn.commit()


def _enrich(row: Any) -> Dict:
    d = dict(row)
    credito     = _centavos_to_reais(d.get("valor_credito"), 0.0)
    parcela_val = _centavos_to_reais(d.get("parcela_valor"), 0.0)
    total_p     = int(d.get("total_parcelas") or 1)
    pago        = int(d.get("parcela_atual")  or 0)
    taxa_pct    = float(d.get("taxa_adm_pct") or 0)
    lance       = _centavos_to_reais(d.get("lance_valor"), 0.0)
    d["valor_credito"]   = credito
    d["parcela_valor"]   = parcela_val
    d["pago_total"]      = round(parcela_val * pago, 2)
    d["taxa_total"]      = round(credito * taxa_pct / 100, 2)
    d["valor_restante"]  = round(parcela_val * max(0, total_p - pago), 2)
    d["progresso"]       = round((pago / total_p) * 100, 1) if total_p > 0 else 0.0
    d["lance_valor"]     = lance
    status = _normalizar_status(d.get("status") or "EM_ANDAMENTO")
    if pago >= total_p:
        status = "QUITADO"
    d["status"] = status
    d["status_label"] = _label_status(status)
    d["integrado_patrimonio"] = bool(d.get("id_patrimonio_projeto") or d.get("id_patrimonio_bem"))
    bloqueios = []
    if int(d.get("parcela_atual") or 0) > 0:
        bloqueios.append("já existem parcelas registradas")
    if bool(d.get("contemplado")):
        bloqueios.append("o consórcio já foi contemplado")
    if int(d.get("lance_valor") or 0) > 0:
        bloqueios.append("há lance registrado")
    d["pode_excluir"] = not bloqueios
    d["motivo_bloqueio_exclusao"] = None if not bloqueios else "Este consórcio não pode ser excluído porque " + ", ".join(bloqueios) + "; use Arquivar para preservar o histórico."
    return d



def _delete_patrimonio_item(conn, uid: int, pid: Optional[int]) -> None:
    if pid:
        conn.execute("DELETE FROM patrimonio WHERE id=? AND usuario_id=?", (int(pid), uid))


def _delete_recorrente_safe(conn, uid: int, recorrente_id: Optional[int]) -> bool:
    if not recorrente_id:
        return True
    execucoes = conn.execute(
        "SELECT e.id AS exec_id, e.lancamento_id, COALESCE(l.realizado,'SIM') AS realizado FROM recorrentes_execucoes e LEFT JOIN lancamentos l ON l.id = e.lancamento_id WHERE e.recorrente_id=? AND e.usuario_id=?",
        (int(recorrente_id), uid),
    ).fetchall()
    for ex in execucoes:
        if str(ex["realizado"] or "SIM").upper() == "SIM":
            return False
    for ex in execucoes:
        if ex["lancamento_id"]:
            conn.execute("DELETE FROM lancamentos WHERE id=? AND usuario_id=?", (int(ex["lancamento_id"]), uid))
        conn.execute("DELETE FROM recorrentes_execucoes WHERE id=?", (int(ex["exec_id"]),))
    conn.execute("DELETE FROM recorrentes WHERE id=? AND usuario_id=?", (int(recorrente_id), uid))
    return True


def _sync_recorrente_consorcio(conn, uid: int, row: Any, nome: str, parcela_valor: int, data_inicio: str, id_cat: Optional[str], id_conta: Optional[int], criar_rec: bool) -> Optional[int]:
    atual_id = int(row["id_recorrente"] or 0) if row and "id_recorrente" in row.keys() and row["id_recorrente"] else 0
    meio = f"conta_{id_conta}" if id_conta else "pix"
    try:
        dia = min(max(int(str(data_inicio or date.today().isoformat())[8:10]), 1), 28)
    except Exception:
        dia = 10
    if criar_rec:
        if atual_id:
            conn.execute(
                "UPDATE recorrentes SET descricao=?, valor=?, dia_vencimento=?, meio_pagamento=?, id_categoria=?, ativo=1 WHERE id=? AND usuario_id=?",
                (f"Parcela consórcio: {nome}", -abs(parcela_valor), dia, meio, id_cat, atual_id, uid),
            )
            return atual_id
        cur = conn.execute(
            "INSERT INTO recorrentes (descricao,valor,dia_vencimento,meio_pagamento,id_categoria,usuario_id,ativo) VALUES (?,?,?,?,?,?,1)",
            (f"Parcela consórcio: {nome}", -abs(parcela_valor), dia, meio, id_cat, uid),
        )
        return cur.lastrowid
    if atual_id:
        conn.execute("UPDATE recorrentes SET ativo=0 WHERE id=? AND usuario_id=?", (atual_id, uid))
    return atual_id or None


def _upsert_patrimonio_consorcio(conn, uid: int, nome: str, valor_credito: int, acumulado: int,
                                 projeto_id: Optional[int] = None, bem_id: Optional[int] = None,
                                 contemplado: bool = False) -> tuple[Optional[int], Optional[int]]:
    hoje = date.today().isoformat()
    if projeto_id:
        conn.execute(
            "UPDATE patrimonio SET descricao=?, instituicao=?, valor=?, acumulado=?, data_atualizacao=? WHERE id=? AND usuario_id=?",
            (f"Projeto consórcio: {nome}", "Consórcio", valor_credito, max(0, acumulado), hoje, projeto_id, uid),
        )
    else:
        cur = conn.execute(
            "INSERT INTO patrimonio (tipo, descricao, instituicao, valor, acumulado, classe_investimento, saldo_devedor, data_atualizacao, prazo_projeto, ano_alvo, usuario_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            ("projeto", f"Projeto consórcio: {nome}", "Consórcio", valor_credito, max(0, acumulado), None, 0, hoje, None, None, uid),
        )
        projeto_id = cur.lastrowid
    if contemplado:
        if bem_id:
            conn.execute(
                "UPDATE patrimonio SET descricao=?, instituicao=?, valor=?, data_atualizacao=? WHERE id=? AND usuario_id=?",
                (f"Bem contemplado: {nome}", "Consórcio", valor_credito, hoje, bem_id, uid),
            )
        else:
            cur = conn.execute(
                "INSERT INTO patrimonio (tipo, descricao, instituicao, valor, acumulado, classe_investimento, saldo_devedor, data_atualizacao, prazo_projeto, ano_alvo, usuario_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                ("bem", f"Bem contemplado: {nome}", "Consórcio", valor_credito, 0, None, 0, hoje, None, None, uid),
            )
            bem_id = cur.lastrowid
    return projeto_id, bem_id


def _lancar(conn, uid: int, valor_cents: int, descricao: str,
            data: str, id_cat: Optional[int], meio: str) -> None:
    conn.execute(
        "INSERT INTO lancamentos (valor,descricao,data_competencia,id_categoria,meio_pagamento,ano_mes_ciclo,usuario_id,realizado) VALUES (?,?,?,?,?,?,?,?)",
        (valor_cents, descricao, data, id_cat, meio, data[:7], uid, "SIM"),
    )


@bp.route("/consorcios", methods=["GET", "POST"])
@login_required
def consorcios():
    uid = int(current_user.id)
    with get_db_connection() as conn:
        _ensure_table(conn)

        if request.method == "POST":
            acao = request.form.get("acao", "add")

            if acao == "add":
                nome           = (request.form.get("nome") or "").strip()
                valor_credito  = _parse_centavos(request.form.get("valor_credito",  "0"))
                parcela_valor  = _parse_centavos(request.form.get("parcela_valor",  "0"))
                total_parcelas = int(request.form.get("total_parcelas") or 1)
                taxa_adm_pct   = _parse_float(request.form.get("taxa_adm_pct") or 0)
                data_inicio    = request.form.get("data_inicio") or date.today().isoformat()
                id_cat         = request.form.get("id_categoria") or None
                id_conta_raw   = request.form.get("id_conta") or None
                id_conta       = int(id_conta_raw) if id_conta_raw else None
                criar_rec      = request.form.get("criar_recorrente") == "1"
                status         = _normalizar_status(request.form.get("status"))

                if not nome:
                    flash("Informe uma descrição.", "danger")
                elif valor_credito <= 0 or parcela_valor <= 0:
                    flash("Informe valores válidos.", "danger")
                else:
                    meio = f"conta_{id_conta}" if id_conta else "pix"
                    id_rec = None
                    if criar_rec:
                        try:
                            dia = int(data_inicio[8:10])
                        except Exception:
                            dia = 10
                        cur = conn.execute(
                            "INSERT INTO recorrentes (descricao,valor,dia_vencimento,meio_pagamento,id_categoria,usuario_id,ativo) VALUES (?,?,?,?,?,?,1)",
                            (f"Parcela consórcio: {nome}", -abs(parcela_valor), min(max(1,dia),28), meio, id_cat, uid),
                        )
                        id_rec = cur.lastrowid
                    cur_cons = conn.execute(
                        "INSERT INTO consorcios (usuario_id,nome,valor_credito,parcela_valor,total_parcelas,taxa_adm_pct,data_inicio,id_categoria,id_conta,id_recorrente,status) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (uid,nome,valor_credito,parcela_valor,total_parcelas,taxa_adm_pct,data_inicio,id_cat,id_conta,id_rec,status),
                    )
                    projeto_id, bem_id = _upsert_patrimonio_consorcio(conn, uid, nome, valor_credito, 0)
                    conn.execute(
                        "UPDATE consorcios SET id_patrimonio_projeto=?, id_patrimonio_bem=? WHERE id=? AND usuario_id=?",
                        (projeto_id, bem_id, cur_cons.lastrowid, uid),
                    )
                    conn.commit()
                    flash(f'Consórcio "{nome}" cadastrado' + (" + recorrência criada" if id_rec else "") + " e integrado ao patrimônio! 🤝", "success")

            elif acao == "del":
                cid = request.form.get("id")
                row = conn.execute("SELECT id_recorrente FROM consorcios WHERE id=? AND usuario_id=?", (cid, uid)).fetchone()
                if row and row["id_recorrente"]:
                    conn.execute("UPDATE recorrentes SET ativo=0 WHERE id=? AND usuario_id=?", (row["id_recorrente"], uid))
                conn.execute("UPDATE consorcios SET ativo=0 WHERE id=? AND usuario_id=?", (cid, uid))
                conn.commit()
                flash("Consórcio arquivado.", "info")

            elif acao == "editar":
                cid = request.form.get("id")
                atual = conn.execute("SELECT * FROM consorcios WHERE id=? AND usuario_id=?", (cid, uid)).fetchone()
                if not atual:
                    flash("Consórcio não encontrado.", "danger")
                else:
                    nome = (request.form.get("nome") or "").strip()
                    valor_credito = _parse_centavos(request.form.get("valor_credito", "0"))
                    parcela_valor = _parse_centavos(request.form.get("parcela_valor", "0"))
                    total_parcelas = int(request.form.get("total_parcelas") or 1)
                    taxa_adm_pct = _parse_float(request.form.get("taxa_adm_pct") or 0)
                    data_inicio = request.form.get("data_inicio") or (atual["data_inicio"] or date.today().isoformat())
                    id_cat = request.form.get("id_categoria") or None
                    id_conta_raw = request.form.get("id_conta") or None
                    id_conta = int(id_conta_raw) if id_conta_raw else None
                    criar_rec = request.form.get("criar_recorrente") == "1"
                    status = _normalizar_status(request.form.get("status"))
                    parcela_atual = int(atual["parcela_atual"] or 0)

                    if not nome:
                        flash("Informe uma descrição.", "danger")
                    elif valor_credito <= 0 or parcela_valor <= 0:
                        flash("Informe valores válidos.", "danger")
                    elif total_parcelas < 1:
                        flash("Informe uma quantidade de parcelas válida.", "danger")
                    elif total_parcelas < parcela_atual:
                        flash("O total de parcelas não pode ser menor que a quantidade já registrada.", "warning")
                    else:
                        rec_id = _sync_recorrente_consorcio(conn, uid, atual, nome, parcela_valor, data_inicio, id_cat, id_conta, criar_rec)
                        status_final = "QUITADO" if parcela_atual >= total_parcelas else status
                        conn.execute(
                            "UPDATE consorcios SET nome=?, valor_credito=?, parcela_valor=?, total_parcelas=?, taxa_adm_pct=?, data_inicio=?, id_categoria=?, id_conta=?, id_recorrente=?, status=? WHERE id=? AND usuario_id=?",
                            (nome, valor_credito, parcela_valor, total_parcelas, taxa_adm_pct, data_inicio, id_cat, id_conta, rec_id, status_final, cid, uid),
                        )
                        acumulado = int(parcela_atual * parcela_valor)
                        projeto_id, bem_id = _upsert_patrimonio_consorcio(
                            conn, uid, nome, valor_credito, acumulado,
                            atual["id_patrimonio_projeto"] if "id_patrimonio_projeto" in atual.keys() else None,
                            atual["id_patrimonio_bem"] if "id_patrimonio_bem" in atual.keys() else None,
                            bool(atual["contemplado"]),
                        )
                        conn.execute(
                            "UPDATE consorcios SET id_patrimonio_projeto=?, id_patrimonio_bem=? WHERE id=? AND usuario_id=?",
                            (projeto_id, bem_id, cid, uid),
                        )
                        conn.commit()
                        flash("Consórcio atualizado.", "success")

            elif acao == "excluir":
                cid = int(request.form.get("id") or 0)
                row = conn.execute("SELECT * FROM consorcios WHERE id=? AND usuario_id=?", (cid, uid)).fetchone()
                if not row:
                    flash("Consórcio não encontrado.", "danger")
                elif int(row["parcela_atual"] or 0) > 0 or bool(row["contemplado"]) or int(row["lance_valor"] or 0) > 0:
                    flash("Este consórcio já possui histórico relevante e só pode ser arquivado.", "warning")
                elif not _delete_recorrente_safe(conn, uid, row["id_recorrente"] if "id_recorrente" in row.keys() else None):
                    flash("Há lançamentos recorrentes já realizados vinculados; use Arquivar para preservar o histórico.", "warning")
                else:
                    _delete_patrimonio_item(conn, uid, row["id_patrimonio_projeto"] if "id_patrimonio_projeto" in row.keys() else None)
                    _delete_patrimonio_item(conn, uid, row["id_patrimonio_bem"] if "id_patrimonio_bem" in row.keys() else None)
                    conn.execute("DELETE FROM consorcios WHERE id=? AND usuario_id=?", (cid, uid))
                    conn.commit()
                    flash("Consórcio excluído com sucesso.", "success")

            elif acao == "parcela":
                cid = request.form.get("id")
                row = conn.execute("SELECT * FROM consorcios WHERE id=? AND usuario_id=?", (cid, uid)).fetchone()
                if row and row["parcela_atual"] < row["total_parcelas"]:
                    proxima = row["parcela_atual"] + 1
                    novo_status = "QUITADO" if proxima >= row["total_parcelas"] else _normalizar_status(row["status"] if "status" in row.keys() else "EM_ANDAMENTO")
                    conn.execute("UPDATE consorcios SET parcela_atual=?, status=? WHERE id=? AND usuario_id=?", (proxima, novo_status, cid, uid))
                    meio = f"conta_{row['id_conta']}" if row["id_conta"] else "pix"
                    competencia_atual = date.today().isoformat()[:7]
                    tag_impl = f"implantacao-consorcio:{cid}:{competencia_atual}"
                    pend = conn.execute(
                        "SELECT id FROM lancamentos WHERE usuario_id = ? AND tags LIKE ? AND substr(COALESCE(ano_mes_ciclo, ano_mes_fatura, data_competencia),1,7) = ? AND COALESCE(realizado,'NAO') = 'NAO' ORDER BY id DESC LIMIT 1",
                        (uid, f'%{tag_impl}%', competencia_atual),
                    ).fetchone()
                    if pend:
                        conn.execute(
                            "UPDATE lancamentos SET valor=?, descricao=?, data_competencia=?, vencimento=?, data_pagamento=?, id_categoria=?, meio_pagamento=?, ano_mes_ciclo=?, realizado='SIM', tags=? WHERE id=? AND usuario_id=?",
                            (-abs(row["parcela_valor"]), f"Parcela {proxima}/{row['total_parcelas']} — {row['nome']}", date.today().isoformat(), date.today().isoformat(), date.today().isoformat(), row["id_categoria"], meio, competencia_atual, tag_impl, int(pend['id']), uid),
                        )
                    else:
                        _lancar(conn, uid, -abs(row["parcela_valor"]),
                                f"Parcela {proxima}/{row['total_parcelas']} — {row['nome']}",
                                date.today().isoformat(), row["id_categoria"], meio, tags=tag_impl)
                    acumulado = int(proxima * int(row['parcela_valor'] or 0))
                    projeto_id, bem_id = _upsert_patrimonio_consorcio(
                        conn,
                        uid,
                        row['nome'],
                        int(row['valor_credito'] or 0),
                        acumulado,
                        row['id_patrimonio_projeto'] if 'id_patrimonio_projeto' in row.keys() else None,
                        row['id_patrimonio_bem'] if 'id_patrimonio_bem' in row.keys() else None,
                        bool(row['contemplado']),
                    )
                    conn.execute(
                        "UPDATE consorcios SET id_patrimonio_projeto=?, id_patrimonio_bem=? WHERE id=? AND usuario_id=?",
                        (projeto_id, bem_id, cid, uid),
                    )
                    conn.commit()
                    flash(f"Parcela {proxima}/{row['total_parcelas']} registrada, lançada e refletida no patrimônio! ✅", "success")
                else:
                    flash("Todas as parcelas já foram registradas.", "warning")

            elif acao == "contemplar":
                cid               = request.form.get("id")
                data_contemplacao = request.form.get("data_contemplacao") or date.today().isoformat()
                lance_valor       = _parse_centavos(request.form.get("lance_valor", "0"))
                row = conn.execute("SELECT * FROM consorcios WHERE id=? AND usuario_id=?", (cid, uid)).fetchone()
                if row:
                    meio = f"conta_{row['id_conta']}" if row["id_conta"] else "pix"
                    if lance_valor > 0:
                        _lancar(conn, uid, -abs(lance_valor),
                                f"Lance contemplação — {row['nome']}",
                                data_contemplacao, row["id_categoria"], meio)
                    conn.execute(
                        "UPDATE consorcios SET contemplado=1,data_contemplacao=?,lance_valor=? WHERE id=? AND usuario_id=?",
                        (data_contemplacao, lance_valor, cid, uid))
                    projeto_id, bem_id = _upsert_patrimonio_consorcio(
                        conn,
                        uid,
                        row['nome'],
                        int(row['valor_credito'] or 0),
                        int((row['parcela_atual'] or 0) * int(row['parcela_valor'] or 0)),
                        row['id_patrimonio_projeto'] if 'id_patrimonio_projeto' in row.keys() else None,
                        row['id_patrimonio_bem'] if 'id_patrimonio_bem' in row.keys() else None,
                        True,
                    )
                    conn.execute(
                        "UPDATE consorcios SET id_patrimonio_projeto=?, id_patrimonio_bem=? WHERE id=? AND usuario_id=?",
                        (projeto_id, bem_id, cid, uid),
                    )
                    conn.commit()
                    flash("Contemplação registrada e patrimônio atualizado! 🏆", "success")

            return redirect(url_for("consorcio.consorcios"))

        rows = conn.execute(
            "SELECT c.*, cat.nome AS cat_nome FROM consorcios c LEFT JOIN categorias cat ON cat.id=c.id_categoria WHERE c.usuario_id=? AND COALESCE(c.ativo,1)=1 ORDER BY c.id DESC",
            (uid,),
        ).fetchall()
        categorias = _fetch_categorias_visiveis(conn, uid)
        contas = conn.execute("SELECT id, nome FROM contas WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall()

    return render_template(
        "consorcios.html",
        consorcios=[_enrich(r) for r in rows],
        categorias=categorias,
        contas=contas,
        hoje=date.today().isoformat(),
        version=APP_VERSION,
    )
