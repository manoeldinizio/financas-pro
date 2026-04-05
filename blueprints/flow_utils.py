from __future__ import annotations

import calendar
from datetime import date
from typing import Any, Optional, Tuple
import sqlite3

from common import _inserir_lancamento, _validar_categoria_subcategoria
from services import _safe_ymd


def normalizar_meio_pagamento(meio_pagamento: Optional[str]) -> str:
    """Normaliza aliases antigos/ambíguos do meio de pagamento.

    Regras principais:
    - ``pix_<id>`` virou alias de ``conta_<id>``
    - ``None``/vazio cai para ``dinheiro``
    - valores conhecidos são preservados
    """
    meio = str(meio_pagamento or "").strip()
    if meio.startswith("pix_"):
        return "conta_" + meio[4:]
    if meio == "":
        return "dinheiro"
    return meio



def resolver_categoria(
    conn,
    uid: int,
    id_categoria: Any = None,
    id_subcategoria: Any = None,
    cat_nome: str = "",
) -> Tuple[Optional[int], Optional[int]]:
    cat_id = id_categoria
    sub_id = id_subcategoria

    if (not cat_id) and cat_nome:
        row = conn.execute(
            """
            SELECT id
              FROM categorias
             WHERE (usuario_id = ? OR usuario_id IS NULL)
               AND LOWER(nome) LIKE ?
               AND COALESCE(ativo, 1) = 1
             ORDER BY usuario_id DESC, id ASC
             LIMIT 1
            """,
            (uid, f"%{str(cat_nome).lower().strip()}%"),
        ).fetchone()
        if row:
            cat_id = row["id"]

    return _validar_categoria_subcategoria(
        conn,
        uid,
        str(cat_id) if cat_id not in (None, "", "None") else None,
        str(sub_id) if sub_id not in (None, "", "None") else None,
    )



def resolver_meio_pagamento(
    conn,
    uid: int,
    meio_pagamento: str = "",
    nome_conta: str = "",
    nome_cartao: str = "",
) -> str:
    meio = normalizar_meio_pagamento(meio_pagamento)
    if meio and meio != "dinheiro":
        return meio

    nome_cartao = (nome_cartao or "").strip().lower()
    if nome_cartao:
        row = conn.execute(
            "SELECT id FROM cartoes WHERE usuario_id = ? AND LOWER(nome) LIKE ? ORDER BY id LIMIT 1",
            (uid, f"%{nome_cartao}%"),
        ).fetchone()
        if row:
            return f"cartao_{row['id']}"

    nome_conta = (nome_conta or "").strip().lower()
    if nome_conta:
        row = conn.execute(
            "SELECT id FROM contas WHERE usuario_id = ? AND LOWER(nome) LIKE ? ORDER BY id LIMIT 1",
            (uid, f"%{nome_conta}%"),
        ).fetchone()
        if row:
            return f"conta_{row['id']}"

    row = conn.execute("SELECT id FROM contas WHERE usuario_id = ? ORDER BY id LIMIT 1", (uid,)).fetchone()
    if row:
        return f"conta_{row['id']}"
    return "dinheiro"



def criar_recorrencia(
    conn,
    uid: int,
    descricao: str,
    valor_centavos: int,
    id_categoria: Optional[int],
    id_subcategoria: Optional[int],
    meio_pagamento: str,
    dia_vencimento: int,
    frequencia: str = "mensal",
    debito_automatico: int = 0,
    dia_semana: Optional[int] = None,
    mes_vencimento: Optional[int] = None,
) -> int:
    frequencia = (frequencia or "mensal").strip().lower()
    if frequencia not in {"mensal", "semanal", "anual"}:
        frequencia = "mensal"

    dia_vencimento = max(1, min(int(dia_vencimento or 1), 31))
    meio = normalizar_meio_pagamento(meio_pagamento)

    if frequencia == "semanal":
        dia_semana = int(dia_semana) if dia_semana is not None else 0
        dia_semana = max(0, min(dia_semana, 6))
        mes_vencimento = None
    elif frequencia == "anual":
        dia_semana = None
        if mes_vencimento is None:
            mes_vencimento = date.today().month
        mes_vencimento = max(1, min(int(mes_vencimento), 12))
    else:
        dia_semana = None
        mes_vencimento = None

    cur = conn.execute(
        """
        INSERT INTO recorrentes (
            usuario_id, descricao, valor, id_categoria, id_subcategoria,
            meio_pagamento, dia_vencimento, debito_automatico,
            frequencia, dia_semana, mes_vencimento, ativo
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
        """,
        (
            uid,
            descricao,
            int(valor_centavos or 0),
            id_categoria,
            id_subcategoria,
            meio,
            dia_vencimento,
            int(bool(debito_automatico)),
            frequencia,
            dia_semana,
            mes_vencimento,
        ),
    )
    return int(cur.lastrowid)



def criar_lancamento_simples(
    conn,
    uid: int,
    valor_centavos: int,
    descricao: str,
    data_competencia: str,
    id_categoria: Optional[int],
    id_subcategoria: Optional[int],
    meio_pagamento: str,
    realizado: str = "SIM",
    cliente_fornecedor: Optional[str] = None,
    notas: Optional[str] = None,
    tags: Optional[str] = None,
    recorrente_flag: int = 0,
    periodicidade: Optional[str] = None,
    vencimento: Optional[str] = None,
    data_pagamento: Optional[str] = None,
) -> int:
    meio = normalizar_meio_pagamento(meio_pagamento)
    data_comp = _safe_ymd(data_competencia) or date.today().isoformat()
    realizado_final = "NAO" if meio.startswith("cartao_") else (realizado or "SIM")
    data_pag = data_pagamento if realizado_final == "SIM" and not meio.startswith("cartao_") else None

    lanc_id = _inserir_lancamento(
        conn,
        uid,
        int(valor_centavos or 0),
        descricao,
        cliente_fornecedor,
        id_categoria,
        id_subcategoria,
        meio,
        data_comp,
        _safe_ymd(vencimento) if vencimento else None,
        _safe_ymd(data_pag) if data_pag else None,
        realizado_final,
        0,
        parcelas_total=1,
        notas=notas,
        tags=tags,
    )

    try:
        conn.execute(
            "UPDATE lancamentos SET recorrente = ?, periodicidade = ? WHERE id = ? AND usuario_id = ?",
            (int(bool(recorrente_flag)), periodicidade, int(lanc_id), uid),
        )
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError):
        pass

    return int(lanc_id)



def dia_referencia_para_recorrencia(
    data_competencia: str,
    frequencia: str = "mensal",
) -> Tuple[int, Optional[int], Optional[int]]:
    dt = _safe_ymd(data_competencia) or date.today().isoformat()
    y, m, d = [int(x) for x in dt.split("-")]
    frequencia = (frequencia or "mensal").strip().lower()

    if frequencia == "semanal":
        return d, date(y, m, d).weekday(), None
    if frequencia == "anual":
        return d, None, m
    return d, None, None



def resumo_meio_pagamento(conn, meio_pagamento: str) -> Tuple[str, str]:
    meio = normalizar_meio_pagamento(meio_pagamento)

    if meio.startswith("conta_"):
        try:
            conta_id = int(meio.split("_", 1)[1])
        except (TypeError, ValueError):
            return "Conta", "Conta"
        row = conn.execute("SELECT nome FROM contas WHERE id = ?", (conta_id,)).fetchone()
        return "Conta", row["nome"] if row else "Conta"

    if meio.startswith("cartao_"):
        try:
            cartao_id = int(meio.split("_", 1)[1])
        except (TypeError, ValueError):
            return "Cartão", "Cartão"
        row = conn.execute("SELECT nome FROM cartoes WHERE id = ?", (cartao_id,)).fetchone()
        return "Cartão", row["nome"] if row else "Cartão"

    aliases = {
        "dinheiro": ("Dinheiro", "Dinheiro"),
        "pix": ("PIX", "PIX"),
        "debito": ("Débito", "Débito"),
        "credito": ("Crédito", "Crédito"),
        "transferencia": ("Transferência", "Transferência"),
    }
    return aliases.get(meio.lower(), ("Dinheiro", "Dinheiro"))



def calcular_melhor_cartao(conn, uid: int, data_compra: str, valor_compra_cent: int = 0) -> list[dict]:
    dt = _safe_ymd(data_compra) or date.today().isoformat()
    y, m, d = [int(x) for x in dt.split("-")]

    rows = conn.execute(
        "SELECT id, nome, limite, dia_fechamento, dia_vencimento FROM cartoes WHERE usuario_id = ? ORDER BY nome",
        (uid,),
    ).fetchall()

    resultado: list[dict] = []
    for c in rows:
        df = int(c["dia_fechamento"] or 1)
        dv = int(c["dia_vencimento"] or 10)

        if d <= df:
            mes_venc = m if dv > df else (m + 1 if m < 12 else 1)
            ano_venc = y if mes_venc >= m else y + 1
        else:
            prox_mes = m + 1 if m < 12 else 1
            prox_ano = y if prox_mes > 1 else y + 1
            fecha_prox = min(df, calendar.monthrange(prox_ano, prox_mes)[1])
            mes_venc = prox_mes if dv > fecha_prox else (prox_mes + 1 if prox_mes < 12 else 1)
            ano_venc = prox_ano if mes_venc >= prox_mes else prox_ano + 1

        max_day = calendar.monthrange(ano_venc, mes_venc)[1]
        venc_date = date(ano_venc, mes_venc, min(dv, max_day))
        compra_date = date(y, m, min(d, calendar.monthrange(y, m)[1]))
        dias_prazo = (venc_date - compra_date).days

        meio = f"cartao_{c['id']}"
        pendente_global_cent = abs(
            int(
                conn.execute(
                    """
                    SELECT COALESCE(SUM(valor), 0) AS total
                      FROM lancamentos
                     WHERE usuario_id = ?
                       AND meio_pagamento = ?
                       AND COALESCE(realizado, 'SIM') = 'NAO'
                    """,
                    (uid, meio),
                ).fetchone()["total"]
                or 0
            )
        )
        limite_cent = int(c["limite"] or 0)
        disponivel_cent = max(0, limite_cent - pendente_global_cent)
        cabe = int(valor_compra_cent or 0) <= disponivel_cent if valor_compra_cent > 0 else True

        resultado.append(
            {
                "id": int(c["id"]),
                "nome": c["nome"],
                "dia_fechamento": df,
                "dia_vencimento": dv,
                "dias_prazo": dias_prazo,
                "vencimento_data": venc_date.strftime("%d/%m/%Y"),
                "limite": round(limite_cent / 100, 2),
                "disponivel": round(disponivel_cent / 100, 2),
                "cabe": cabe,
            }
        )

    resultado.sort(key=lambda x: (0 if x["cabe"] else 1, -x["dias_prazo"], -x["disponivel"]))
    return resultado
