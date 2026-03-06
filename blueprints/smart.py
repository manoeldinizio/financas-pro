from __future__ import annotations

import re
import calendar
from datetime import date, datetime, timedelta
from typing import Any, Dict, Optional, Tuple

from services import _parse_centavos, _safe_ymd, _centavos_to_reais
from services_v21_additions import sugerir_categoria_alta_confianca


_DATE_PATTERNS = [
    re.compile(r"\b(\d{4}-\d{2}-\d{2})\b"),
    re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b"),
    re.compile(r"\b(\d{1,2})-(\d{1,2})(?:-(\d{2,4}))?\b"),
]

_MONEY_RE = re.compile(r"(?i)(?:r\$\s*)?([+-])?\s*(\d{1,3}(?:[.\s]\d{3})*(?:[\,\.]\d{1,2})?|\d+(?:[\,\.]\d{1,2})?)")

_EXPENSE_HINTS = (
    "gastei", "paguei", "pagar", "compra", "comprei", "debito", "débito", "pix", "boleto",
    "ifood", "uber", "99", "mercado", "supermercado", "farmacia", "farmácia", "combustivel", "combustível",
)

_INCOME_HINTS = (
    "recebi", "receber", "salario", "salário", "venda", "vendi", "renda", "bonus", "bônus", "cashback",
    "reembolso", "restituicao", "restituição", "pix recebido", "entrada",
)

_PENDING_HINTS = (
    "pendente", "a pagar", "pagar", "vencer", "vencimento", "boleto", "conta de", "fatura",
)


def _extract_date(text: str) -> Tuple[Optional[str], str]:
    t = text
    today = date.today()

    if re.search(r"\bontem\b", t, flags=re.I):
        dt = today - timedelta(days=1)
        t = re.sub(r"\bontem\b", "", t, flags=re.I)
        return dt.isoformat(), t

    if re.search(r"\bhoje\b", t, flags=re.I):
        t = re.sub(r"\bhoje\b", "", t, flags=re.I)
        return today.isoformat(), t

    m = _DATE_PATTERNS[0].search(t)
    if m:
        dt = _safe_ymd(m.group(1))
        if dt:
            t = t.replace(m.group(1), " ")
            return dt, t

    m = _DATE_PATTERNS[1].search(t)
    if m:
        d, mo = int(m.group(1)), int(m.group(2))
        y_raw = m.group(3)
        y = int(y_raw) if y_raw else today.year
        if y < 100:
            y += 2000
        try:
            dt = date(y, mo, d).isoformat()
            t = t.replace(m.group(0), " ")
            return dt, t
        except Exception:
            pass

    m = _DATE_PATTERNS[2].search(t)
    if m:
        d, mo = int(m.group(1)), int(m.group(2))
        y_raw = m.group(3)
        y = int(y_raw) if y_raw else today.year
        if y < 100:
            y += 2000
        try:
            dt = date(y, mo, d).isoformat()
            t = t.replace(m.group(0), " ")
            return dt, t
        except Exception:
            pass

    return None, t


def _extract_money(text: str) -> Tuple[Optional[int], Optional[str], str]:
    t = text

    m = re.search(r"(?i)r\$\s*[+-]?\s*[\d\.\s]+(?:[\,\.]\d{1,2})?", t)
    if m:
        token = m.group(0)
        cent = _parse_centavos(token)
        t = t.replace(token, " ")
        return cent, token, t

    matches = list(_MONEY_RE.finditer(t))
    if not matches:
        return None, None, t

    m = matches[-1]
    token = m.group(0)
    cent = _parse_centavos(token)
    t = t.replace(token, " ")
    return cent, token, t


def _infer_sign(text: str, centavos_abs: int) -> int:
    tl = text.lower()
    if any(k in tl for k in _INCOME_HINTS):
        return +abs(int(centavos_abs))
    if any(k in tl for k in _EXPENSE_HINTS):
        return -abs(int(centavos_abs))
    return -abs(int(centavos_abs))


def _clean_desc(text: str) -> str:
    t = text.strip()
    t = re.sub(r"(?i)\b(gastei|paguei|pagar|recebi|entrada|saída|saida|compra|comprei|pix|r\$)\b", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" -–—\t\n\r")
    return t


def _default_meio_pagamento(conn, uid: int) -> str:
    row = conn.execute(
        "SELECT meio_pagamento FROM lancamentos WHERE usuario_id = ? ORDER BY id DESC LIMIT 1",
        (uid,),
    ).fetchone()
    if row and row["meio_pagamento"]:
        return str(row["meio_pagamento"])

    conta = conn.execute(
        "SELECT id FROM contas WHERE usuario_id = ? ORDER BY id ASC LIMIT 1",
        (uid,),
    ).fetchone()
    if conta:
        return f"conta_{int(conta['id'])}"

    cartao = conn.execute(
        "SELECT id FROM cartoes WHERE usuario_id = ? ORDER BY id ASC LIMIT 1",
        (uid,),
    ).fetchone()
    if cartao:
        return f"cartao_{int(cartao['id'])}"

    cur = conn.execute(
        "INSERT INTO contas (nome, saldo_inicial, saldo_atual, usuario_id, compartilhada) VALUES (?,?,?,?,0)",
        ("Carteira", 0, 0, uid),
    )
    return f"conta_{int(cur.lastrowid)}"


def parse_entrada_rapida(conn, uid: int, texto: str, *, default_mes: Optional[str] = None) -> Dict[str, Any]:
    raw = (texto or "").strip()
    if not raw:
        return {"ok": False, "error": "Texto vazio."}

    dt, t1 = _extract_date(raw)
    if not dt:
        if default_mes and re.fullmatch(r"\d{4}-\d{2}", default_mes):
            y, m = int(default_mes[:4]), int(default_mes[5:7])
            dt = date(y, m, min(date.today().day, calendar.monthrange(y, m)[1])).isoformat()
        else:
            dt = date.today().isoformat()

    cent, token, t2 = _extract_money(t1)
    if cent is None or int(cent) == 0:
        return {"ok": False, "error": "Não consegui identificar um valor (ex.: 'R$ 50')."}

    valor = _infer_sign(t1, abs(int(cent)))
    desc = _clean_desc(t2) or "Entrada rápida"
    meio = _default_meio_pagamento(conn, uid)

    realizado = "SIM"
    vencimento = None
    if any(k in raw.lower() for k in _PENDING_HINTS):
        realizado = "NAO"
        vencimento = dt

    # categoria por regras/histórico
    cat_id = None
    sub_id = None
    cat_nome = ""
    fonte = "none"
    confianca = 0.0

    try:
        sug = sugerir_categoria_alta_confianca(conn, uid, desc, int(valor), limiar=0.85) or {}
        if sug.get("id_categoria"):
            cat_id = int(sug["id_categoria"])
            sub_id = int(sug["id_subcategoria"]) if sug.get("id_subcategoria") is not None else None
            cat_nome = str(sug.get("nome_categoria") or "")
            confianca = float(sug.get("confianca") or 0.0)
            fonte = "regra" if confianca >= 0.999 else "historico"
    except Exception:
        pass

    # coerência de sinal com tipo
    if cat_id:
        try:
            tipo = conn.execute("SELECT tipo FROM categorias WHERE id = ?", (cat_id,)).fetchone()
            if tipo and tipo["tipo"] == "Receita" and valor < 0:
                valor = abs(int(valor))
            if tipo and tipo["tipo"] == "Despesa" and valor > 0:
                valor = -abs(int(valor))
        except Exception:
            pass

    return {
        "ok": True,
        "raw": raw,
        "valor_centavos": int(valor),
        "valor_reais": _centavos_to_reais(int(valor), 0.0),
        "descricao": desc,
        "data_competencia": dt,
        "vencimento": vencimento,
        "data_pagamento": dt if realizado == "SIM" and not meio.startswith("cartao_") else None,
        "realizado": "NAO" if meio.startswith("cartao_") else realizado,
        "meio_pagamento": meio,
        "id_categoria": cat_id,
        "id_subcategoria": sub_id,
<<<<<<< HEAD
        "categoria_nome": cat_nome,  # legado
        "cat_nome": cat_nome,  # BUG-N05 FIX: alias compatível com lancar_texto.py
=======
        "categoria_nome": cat_nome,  # legado - mantido para compatibilidade
        "cat_nome": cat_nome,          # BUG-N05 FIX: alias padrão (compatível com lancar_texto.py)
>>>>>>> 7edfe9e1310fd5ceebbf03765b45aa5906ab50f4
        "fonte_categoria": fonte,
        "confianca_categoria": confianca,
    }


def responder_assistente(conn, uid: int, pergunta: str, mes: str) -> Dict[str, Any]:
    p = (pergunta or "").strip().lower()
    if not p:
        return {"ok": False, "answer": "Escreva uma pergunta."}

    date_expr = "COALESCE(data_pagamento, data_competencia)"

    if any(k in p for k in ("quanto posso gastar", "posso gastar", "limite diario", "limite diário", "por dia", "por semana")):
        orc = conn.execute(
            """SELECT COALESCE(SUM(o.valor),0) AS t
               FROM orcamentos o
               JOIN categorias c ON c.id = o.id_categoria
               WHERE o.usuario_id = ? AND o.ano_mes = ? AND c.tipo = 'Despesa'""",
            (uid, mes),
        ).fetchone()["t"]
        orc_r = abs(_centavos_to_reais(orc, 0.0))

        desp = conn.execute(
            f"SELECT COALESCE(SUM(valor),0) AS t FROM lancamentos WHERE usuario_id = ? AND valor < 0 AND COALESCE(realizado,'SIM')='SIM' AND strftime('%Y-%m', {date_expr}) = ?",
            (uid, mes),
        ).fetchone()["t"]
        desp_r = abs(_centavos_to_reais(desp, 0.0))

        base = orc_r
        if base <= 0:
            return {"ok": True, "answer": "Ainda não tenho orçamento suficiente para calcular. Defina orçamentos por categoria em Orçamento."}

        ano, mes_num = int(mes[:4]), int(mes[5:7])
        dias_mes = calendar.monthrange(ano, mes_num)[1]
        hoje = date.today()
        dia_atual = hoje.day if (hoje.year == ano and hoje.month == mes_num) else dias_mes
        dias_rest = max(1, dias_mes - dia_atual + 1)

        restante = max(0.0, base - desp_r)
        lim_dia = restante / dias_rest
        lim_sem = lim_dia * 7

        def fmt(v: float) -> str:
            return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

        return {
            "ok": True,
            "answer": f"Pelo seu orçamento, você tem cerca de **R$ {fmt(lim_dia)} por dia** (≈ R$ {fmt(lim_sem)} por semana). Restante: **R$ {fmt(restante)}** em {dias_rest} dia(s).",
        }

    if any(k in p for k in ("maiores gastos", "top gastos", "onde gastei", "por categoria")):
        rows = conn.execute(
            f"""SELECT COALESCE(c.nome,'Sem categoria') AS cat, ABS(COALESCE(SUM(l.valor),0)) AS t
                FROM lancamentos l
                LEFT JOIN categorias c ON c.id = l.id_categoria
                WHERE l.usuario_id = ? AND l.valor < 0 AND COALESCE(l.realizado,'SIM')='SIM'
                  AND strftime('%Y-%m', {date_expr}) = ?
                GROUP BY l.id_categoria
                ORDER BY t DESC
                LIMIT 5""",
            (uid, mes),
        ).fetchall()
        if not rows:
            return {"ok": True, "answer": "Ainda não há despesas realizadas nesse mês."}

        def fmt(v: float) -> str:
            return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")

        linhas = []
        for r in rows:
            v = abs(_centavos_to_reais(r["t"], 0.0))
            linhas.append(f"• {r['cat']}: R$ {fmt(v)}")

        return {
            "ok": True,
            "answer": "Principais despesas de " + mes + ":\n" + "\n".join(linhas),
        }
