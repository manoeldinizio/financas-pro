"""
FinançasPro v28+ — Integração com Telegram Bot

Comandos disponíveis:
  /start         — Apresentação e instruções de vinculação
  /vincular XXXX — Vincula o Telegram à conta do sistema via código
  /saldo         — Saldo atual de todas as contas
  /resumo        — Resumo financeiro do mês atual
  /lancar <texto>— Registra lançamento via linguagem natural
  /pendentes     — Lista pagamentos pendentes
  /metas         — Progresso das metas
  /orcamento     — Status do orçamento do mês
  /alertas       — Configura notificações
  /ajuda         — Lista de comandos

Notificações automáticas (via scheduler):
  - Vencimentos do dia / próximos 3 dias
  - Orçamento acima do limite configurado
  - Resumo semanal (segunda-feira)
  - Confirmação de lançamento (opcional)
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
from datetime import date, datetime
from typing import Optional, List

import requests as _req
from flask import Blueprint, jsonify, request, url_for
from flask_login import current_user, login_required

from database import get_db_connection
from settings import TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET, APP_BASE_URL, APP_VERSION  # BUG-N04 FIX

log = logging.getLogger(__name__)
bp = Blueprint("telegram_bot", __name__)

# TG-009: rate limiting em memória {chat_id: [timestamps]}
_rate_limit: dict = {}
_RATE_LIMIT_MAX = 20  # mensagens por minuto

def _verificar_rate_limit(chat_id: str) -> bool:
    """Retorna False se o chat_id excedeu o limite de mensagens."""
    import time
    agora = time.time()
    janela = [t for t in _rate_limit.get(chat_id, []) if agora - t < 60]
    if len(janela) >= _RATE_LIMIT_MAX:
        return False
    _rate_limit[chat_id] = janela + [agora]
    return True

# TG-003: lançamentos aguardando confirmação {temp_id: {uid, dados}}
_pendentes_confirmacao: dict = {}

# ── Helpers de envio ─────────────────────────────────────────────────────────

def _api(method: str, **kwargs) -> dict:
    """Chama um método da Bot API do Telegram."""
    if not TELEGRAM_BOT_TOKEN:
        return {}
    try:
        r = _req.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}",
            json=kwargs, timeout=10
        )
        return r.json()
    except Exception as e:
        log.error("[Telegram] Erro na chamada %s: %s", method, e)
        return {}


def enviar_mensagem(chat_id: str | int, texto: str,
                    parse_mode: str = "HTML",
                    reply_markup: dict = None) -> bool:
    """Envia mensagem para um chat_id."""
    params = {"chat_id": chat_id, "text": texto, "parse_mode": parse_mode}
    if reply_markup:
        params["reply_markup"] = reply_markup
    result = _api("sendMessage", **params)
    return result.get("ok", False)


def enviar_para_usuario(usuario_id: int, texto: str) -> bool:
    """Envia mensagem para todos os chats vinculados a um usuario_id."""
    if not TELEGRAM_BOT_TOKEN:
        return False
    try:
        with get_db_connection() as conn:
            chats = conn.execute(
                "SELECT chat_id FROM telegram_usuarios WHERE usuario_id=? AND ativo=1",
                (usuario_id,)
            ).fetchall()
        ok = False
        for c in chats:
            ok = enviar_mensagem(c["chat_id"], texto) or ok
        return ok
    except Exception as e:
        log.error("[Telegram] enviar_para_usuario erro: %s", e)
        return False


def registrar_webhook() -> dict:
    """Registra o webhook do bot no Telegram e atualiza a lista de comandos (TG-CMDS-001 v44)."""
    if not TELEGRAM_BOT_TOKEN or not APP_BASE_URL:
        return {"ok": False, "erro": "BOT_TOKEN ou APP_BASE_URL não configurados"}
    url = f"{APP_BASE_URL.rstrip('/')}/telegram/webhook"
    resultado = _api("setWebhook", url=url, secret_token=TELEGRAM_WEBHOOK_SECRET or "")

    # TG-CMDS-001 v44: registra lista de comandos no Telegram para aparecer no autocomplete
    _registrar_comandos_bot()

    return resultado


def _registrar_comandos_bot() -> None:
    """TG-CMDS-001 v44: chama setMyCommands para exibir atalhos no Telegram."""
    comandos = [
        {"command": "resumo",     "description": "Resumo financeiro do mês"},
        {"command": "saldo",      "description": "Saldo de todas as contas"},
        {"command": "extrato",    "description": "Últimas transações (ex: /extrato 10)"},
        {"command": "categorias", "description": "Gastos por categoria com orçamento"},
        {"command": "orcamento",  "description": "Status do orçamento mensal"},
        {"command": "metas",      "description": "Progresso das metas financeiras"},
        {"command": "pendentes",  "description": "Pagamentos pendentes"},
        {"command": "lancar",     "description": "Registrar gasto (ex: /lancar café 8 reais)"},
        {"command": "ia",         "description": "Pergunte ao assistente IA"},
        {"command": "alertas",    "description": "Ver configurações de alertas"},
        {"command": "vincular",   "description": "Vincular sua conta FinançasPro"},
        {"command": "ajuda",      "description": "Ver todos os comandos disponíveis"},
    ]
    try:
        _api("setMyCommands", commands=comandos)
    except Exception as e:
        import logging as _log
        _log.getLogger(__name__).warning("[Telegram] Falha ao registrar comandos: %s", e)





# ── Formatação ───────────────────────────────────────────────────────────────

def _brl(centavos) -> str:
    try:
        v = float(centavos or 0) / 100
        return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except Exception:
        return "R$ 0,00"


def _brl_r(reais) -> str:
    try:
        v = float(reais or 0)
        return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except Exception:
        return "R$ 0,00"


def _barra(pct: float, largura: int = 10) -> str:
    pct = max(0.0, min(100.0, pct))
    cheios = int(pct / 100 * largura)
        
    return "█" * cheios + "░" * (largura - cheios) + f" {pct:.0f}%"


# ── Queries reutilizáveis ────────────────────────────────────────────────────

def _get_usuario_id(chat_id: str) -> Optional[int]:
    """Retorna usuario_id vinculado ao chat_id, ou None."""
    try:
        with get_db_connection() as conn:
            row = conn.execute(
                "SELECT usuario_id FROM telegram_usuarios WHERE chat_id=? AND ativo=1",
                (str(chat_id),)
            ).fetchone()
        return int(row["usuario_id"]) if row else None
    except Exception:
        return None


def _kpis_mes(conn, uid: int, mes_ym: str) -> dict:
    """Retorna KPIs do mês: receitas, despesas, saldo.
    TG-006: usa _visao_where para incluir casas compartilhadas (igual ao app web)."""
    from common import _visao_where
    where_v, params_v, _, _ = _visao_where(conn, uid)
    date_expr = "COALESCE(data_pagamento, data_competencia)"
    rec = conn.execute(
        f"SELECT COALESCE(SUM(valor),0) AS t FROM lancamentos "
        f"WHERE {where_v} AND strftime('%Y-%m',{date_expr})=? AND valor>0",
        (*params_v, mes_ym)
    ).fetchone()["t"]
    desp = conn.execute(
        f"SELECT COALESCE(SUM(valor),0) AS t FROM lancamentos "
        f"WHERE {where_v} AND strftime('%Y-%m',{date_expr})=? AND valor<0",
        (*params_v, mes_ym)
    ).fetchone()["t"]
    return {
        "receitas": float(rec or 0) / 100,
        "despesas": abs(float(desp or 0) / 100),
        "saldo": (float(rec or 0) + float(desp or 0)) / 100,
    }


# ── Handlers de comando ──────────────────────────────────────────────────────

def cmd_start(chat_id: str, uid: Optional[int], args: str) -> None:
    # TG-005: se veio com código via deep link, vincula automaticamente
    if args.strip() and not uid:
        cmd_vincular(chat_id, uid, args.strip())
        return
    if uid:
        enviar_mensagem(chat_id, (
            "👋 Olá! Você já está vinculado ao <b>FinançasPro</b>.\n\n"
            "Digite /ajuda para ver todos os comandos disponíveis."
        ))
        return
    enviar_mensagem(chat_id, (
        "💰 <b>Bem-vindo ao FinançasPro Bot!</b>\n\n"
        "Para começar, você precisa vincular este chat à sua conta:\n\n"
        "1️⃣ Acesse o site do FinançasPro\n"
        "2️⃣ Vá em <b>Configurações → Telegram</b>\n"
        "3️⃣ Gere um código de vinculação\n"
        "4️⃣ Envie aqui: <code>/vincular SEU_CODIGO</code>\n\n"
        "Após vincular, você terá acesso a todos os recursos do bot! 🚀"
    ))


def cmd_vincular(chat_id: str, uid: Optional[int], args: str) -> None:
    codigo = args.strip()
    if not codigo:
        enviar_mensagem(chat_id, "⚠️ Uso: <code>/vincular SEU_CODIGO</code>")
        return
    try:
        with get_db_connection() as conn:
            # Buscar código válido (gerado nos últimos 10 minutos)
            row = conn.execute(
                """SELECT usuario_id FROM telegram_codigos
                   WHERE codigo=? AND usado=0
                   AND criado_em > datetime('now', '-10 minutes')""",
                (codigo,)
            ).fetchone()
            if not row:
                enviar_mensagem(chat_id, "❌ Código inválido ou expirado. Gere um novo em Configurações → Telegram.")
                return
            novo_uid = row["usuario_id"]
            # Verificar se já existe vinculação
            existente = conn.execute(
                "SELECT id FROM telegram_usuarios WHERE chat_id=?", (str(chat_id),)
            ).fetchone()
            if existente:
                conn.execute(
                    "UPDATE telegram_usuarios SET usuario_id=?, ativo=1 WHERE chat_id=?",
                    (novo_uid, str(chat_id))
                )
            else:
                conn.execute(
                    "INSERT INTO telegram_usuarios (chat_id, usuario_id) VALUES (?,?)",
                    (str(chat_id), novo_uid)
                )
            conn.execute("UPDATE telegram_codigos SET usado=1 WHERE codigo=?", (codigo,))
            conn.commit()
            u = conn.execute("SELECT nome FROM usuarios WHERE id=?", (novo_uid,)).fetchone()
            nome = u["nome"] if u else "Usuário"
        enviar_mensagem(chat_id, (
            f"✅ <b>Vinculado com sucesso, {nome}!</b>\n\n"
            "Agora você pode usar todos os comandos:\n"
            "/saldo — Ver saldos\n"
            "/resumo — Resumo do mês\n"
            "/lancar <texto> — Registrar gasto\n"
            "/ajuda — Ver todos os comandos"
        ))
    except Exception as e:
        log.error("[Telegram] cmd_vincular erro: %s", e)
        enviar_mensagem(chat_id, "❌ Erro ao vincular. Tente novamente.")


def cmd_saldo(chat_id: str, uid: int) -> None:
    try:
        with get_db_connection() as conn:
            # BUG-T04 FIX: verificação defensiva de schema (compatibilidade com DBs antigos)
            try:
                conn.execute("SELECT saldo_atual FROM contas LIMIT 1")
            except Exception:
                try:
                    conn.execute("ALTER TABLE contas ADD COLUMN saldo_atual INTEGER NOT NULL DEFAULT 0")
                    conn.commit()
                except Exception:
                    pass
            contas = conn.execute(
                "SELECT nome, saldo_atual FROM contas WHERE usuario_id=? ORDER BY nome",
                (uid,)
            ).fetchall()
            # BUG-T01 FIX: colunas corretas são 'limite' (não limite_credito).
            # gasto_atual é calculado dinamicamente via lançamentos do mês.
            mes_ym_atual = date.today().strftime("%Y-%m")
            cartoes = conn.execute(
                """SELECT c.nome, c.limite,
                          COALESCE((
                              SELECT ABS(SUM(l.valor))
                              FROM lancamentos l
                              WHERE l.meio_pagamento = 'cartao_' || CAST(c.id AS TEXT)
                                AND l.usuario_id = c.usuario_id
                                AND l.ano_mes_fatura = ?
                          ), 0) AS gasto_atual
                   FROM cartoes c WHERE c.usuario_id=?""",
                (mes_ym_atual, uid,)
            ).fetchall()

        linhas = ["💳 <b>Saldos das suas contas</b>\n"]
        total = 0.0
        for c in contas:
            s = float(c["saldo_atual"] or 0) / 100
            total += s
            emoji = "📈" if s >= 0 else "📉"
            linhas.append(f"{emoji} <b>{c['nome']}</b>: {_brl_r(s)}")

        if cartoes:
            linhas.append("\n💳 <b>Cartões de crédito</b>")
            for c in cartoes:
                lim = float(c["limite"] or 0) / 100
                gasto = float(c["gasto_atual"] or 0) / 100
                disp = lim - gasto
                pct = (gasto / lim * 100) if lim > 0 else 0
                linhas.append(f"🔲 <b>{c['nome']}</b>: {_brl_r(gasto)} usado de {_brl_r(lim)} ({pct:.0f}%)\n   Disponível: {_brl_r(disp)}")

        linhas.append(f"\n💰 <b>Total disponível: {_brl_r(total)}</b>")
        enviar_mensagem(chat_id, "\n".join(linhas))
    except Exception as e:
        import traceback
        log.error("[Telegram] cmd_saldo erro: %s\n%s", e, traceback.format_exc())
        enviar_mensagem(chat_id, f"❌ Erro ao buscar saldos: {type(e).__name__}")


def cmd_resumo(chat_id: str, uid: int, args: str = "") -> None:
    """TG-007: aceita mês opcional ex: /resumo 2026-01 ou /resumo 01"""
    try:
        mes_ym = date.today().strftime("%Y-%m")
        arg = args.strip()
        if arg:
            if re.match(r"^\d{4}-\d{2}$", arg):
                mes_ym = arg
            elif re.match(r"^\d{1,2}$", arg):
                mes_ym = f"{date.today().year}-{int(arg):02d}"
        with get_db_connection() as conn:
            kpis = _kpis_mes(conn, uid, mes_ym)
            # Top 3 categorias de despesa
            top_cats = conn.execute(
                """SELECT c.nome AS cat, ABS(SUM(l.valor)) AS total
                   FROM lancamentos l
                   LEFT JOIN categorias c ON c.id = l.id_categoria
                   WHERE l.usuario_id=?
                     AND strftime('%Y-%m', COALESCE(l.data_pagamento,l.data_competencia))=?
                     AND l.valor < 0
                   GROUP BY l.id_categoria
                   ORDER BY total DESC LIMIT 3""",
                (uid, mes_ym)
            ).fetchall()
            # Score
            score_row = conn.execute(
                "SELECT score, nivel FROM score_historico WHERE usuario_id=? ORDER BY ano_mes DESC LIMIT 1",
                (uid,)
            ).fetchone()

        mes_nome = ["Jan","Fev","Mar","Abr","Mai","Jun","Jul","Ago","Set","Out","Nov","Dez"][int(mes_ym[5:7])-1]
        taxa = (kpis["saldo"] / kpis["receitas"] * 100) if kpis["receitas"] > 0 else 0

        linhas = [
            f"📊 <b>Resumo de {mes_nome}/{mes_ym[:4]}</b>\n",
            f"📥 Receitas:  <b>{_brl_r(kpis['receitas'])}</b>",
            f"📤 Despesas:  <b>{_brl_r(kpis['despesas'])}</b>",
            f"{'📈' if kpis['saldo']>=0 else '📉'} Saldo:     <b>{_brl_r(kpis['saldo'])}</b>",
            f"💾 Poupança:  <b>{taxa:.1f}%</b>",
        ]
        if top_cats:
            linhas.append("\n🏆 <b>Top gastos por categoria</b>")
            for i, c in enumerate(top_cats, 1):
                linhas.append(f"  {i}. {c['cat'] or 'Sem categoria'}: {_brl(c['total'])}")
        if score_row:
            linhas.append(f"\n⭐ Score financeiro: <b>{score_row['score']}/100</b> ({score_row['nivel']})")

        enviar_mensagem(chat_id, "\n".join(linhas))
    except Exception as e:
        log.error("[Telegram] cmd_resumo: %s", e)
        enviar_mensagem(chat_id, "❌ Erro ao gerar resumo.")


def cmd_lancar(chat_id: str, uid: int, texto: str) -> None:
    if not texto.strip():
        enviar_mensagem(chat_id, (
            "✍️ <b>Como usar:</b>\n"
            "<code>/lancar paguei 45 reais no mercado ontem</code>\n"
            "<code>/lancar recebi 3000 de salário hoje no nubank</code>\n"
            "<code>/lancar 120 conta de luz vencimento 15</code>"
        ))
        return
    try:
        from blueprints.lancar_texto import _parse_linguagem_natural
        with get_db_connection() as conn:
            parsed = _parse_linguagem_natural(texto, conn, uid)
            if not parsed.get("valor"):
                enviar_mensagem(chat_id, "⚠️ Não consegui identificar o valor. Exemplo: <code>/lancar paguei 50 reais no mercado</code>")
                return

            valor = parsed["valor"]
            descricao = parsed.get("descricao") or texto[:60]
            data_comp = parsed.get("data") or date.today().isoformat()
            cat_id = parsed.get("id_categoria")
            meio = parsed.get("meio_pagamento") or "dinheiro"
            cat_nome = parsed.get("cat_nome") or "Sem categoria"
            tipo = "📥 Receita" if valor > 0 else "📤 Despesa"

            # TG-003: guardar pendente e pedir confirmação via inline keyboard
            import secrets as _sec
            temp_id = _sec.token_hex(6)
            _pendentes_confirmacao[temp_id] = {
                "uid": uid, "valor": valor, "descricao": descricao,
                "data": data_comp, "cat_id": cat_id, "meio": meio,
            }
            teclado = {
                "inline_keyboard": [[
                    {"text": "✅ Confirmar", "callback_data": f"confirm_lancar:{temp_id}"},
                    {"text": "❌ Cancelar",  "callback_data": f"cancel_lancar:{temp_id}"},
                ]]
            }
            enviar_mensagem(chat_id, (
                f"📋 <b>Confirma o lançamento?</b>\n\n"
                f"{tipo}: <b>{_brl(abs(valor))}</b>\n"
                f"📝 {descricao}\n"
                f"📁 {cat_nome}\n"
                f"📅 {data_comp}\n"
                f"💳 {meio}"
            ), reply_markup=teclado)
    except Exception as e:
        log.error("[Telegram] cmd_lancar: %s", e)
        enviar_mensagem(chat_id, "❌ Erro ao processar lançamento.")


def cmd_pendentes(chat_id: str, uid: int) -> None:
    try:
        with get_db_connection() as conn:
            rows = conn.execute(
                """SELECT l.descricao, l.valor, l.vencimento,
                          c.nome AS cat
                   FROM lancamentos l
                   LEFT JOIN categorias c ON c.id = l.id_categoria
                   WHERE l.usuario_id=?
                     AND COALESCE(l.realizado,'SIM') = 'NAO'
                   ORDER BY l.vencimento ASC LIMIT 10""",
                (uid,)
            ).fetchall()

        if not rows:
            enviar_mensagem(chat_id, "✅ Você não tem lançamentos pendentes! 🎉")
            return

        linhas = [f"⏳ <b>Pendentes ({len(rows)})</b>\n"]
        for r in rows:
            v = float(r["valor"] or 0) / 100
            venc = r["vencimento"] or "—"
            emoji = "🔴" if venc and venc < date.today().isoformat() else "🟡"
            linhas.append(f"{emoji} <b>{r['descricao'][:30]}</b>\n   {_brl_r(abs(v))} · venc {venc}")

        enviar_mensagem(chat_id, "\n".join(linhas))
    except Exception as e:
        log.error("[Telegram] cmd_pendentes: %s", e)
        enviar_mensagem(chat_id, "❌ Erro ao buscar pendentes.")


def cmd_metas(chat_id: str, uid: int) -> None:
    try:
        with get_db_connection() as conn:
            metas = conn.execute(
                """SELECT nome, valor_alvo, valor_atual, data_prazo, icone
                   FROM metas WHERE usuario_id=? AND ativa=1
                   ORDER BY data_prazo ASC LIMIT 8""",
                (uid,)
            ).fetchall()

        if not metas:
            enviar_mensagem(chat_id, "🎯 Você não tem metas ativas. Crie uma no app!")
            return

        linhas = ["🎯 <b>Suas metas ativas</b>\n"]
        for m in metas:
            alvo = float(m["valor_alvo"] or 0) / 100
            atual = float(m["valor_atual"] or 0) / 100
            pct = (atual / alvo * 100) if alvo > 0 else 0
            icone = m["icone"] or "🎯"
            prazo = f" · prazo {m['data_prazo']}" if m["data_prazo"] else ""
            linhas.append(
                f"{icone} <b>{m['nome']}</b>{prazo}\n"
                f"   {_barra(pct, 8)}\n"
                f"   {_brl_r(atual)} de {_brl_r(alvo)}"
            )

        enviar_mensagem(chat_id, "\n".join(linhas))
    except Exception as e:
        log.error("[Telegram] cmd_metas: %s", e)
        enviar_mensagem(chat_id, "❌ Erro ao buscar metas.")


def cmd_orcamento(chat_id: str, uid: int) -> None:
    try:
        mes_ym = date.today().strftime("%Y-%m")
        with get_db_connection() as conn:
            # BUG-T02 FIX: colunas corretas: 'valor' (limite), 'ano_mes' (não 'mes').
            # 'valor_atual' (gasto real) deve ser calculado via lancamentos.
            orcamentos = conn.execute(
                """SELECT o.valor AS valor_limite,
                          COALESCE((
                              SELECT ABS(SUM(l.valor))
                              FROM lancamentos l
                              WHERE l.id_categoria = o.id_categoria
                                AND l.usuario_id = o.usuario_id
                                AND strftime('%Y-%m', COALESCE(l.data_pagamento, l.data_competencia)) = o.ano_mes
                                AND l.valor < 0
                          ), 0) AS valor_atual,
                          c.nome AS cat
                   FROM orcamentos o
                   LEFT JOIN categorias c ON c.id = o.id_categoria
                   WHERE o.usuario_id=? AND o.ano_mes=?
                   ORDER BY valor_atual DESC LIMIT 8""",
                (uid, mes_ym)
            ).fetchall()
            kpis = _kpis_mes(conn, uid, mes_ym)

        if not orcamentos:
            enviar_mensagem(chat_id, "📊 Nenhum orçamento configurado para este mês.")
            return

        linhas = [f"📊 <b>Orçamento — {mes_ym}</b>\n",
                  f"Despesas totais: {_brl_r(kpis['despesas'])}\n"]

        for o in orcamentos:
            lim = float(o["valor_limite"] or 0) / 100
            gasto = float(o["valor_atual"] or 0) / 100
            pct = (gasto / lim * 100) if lim > 0 else 0
            status = "🔴" if pct >= 100 else "🟠" if pct >= 80 else "🟢"
            linhas.append(
                f"{status} <b>{o['cat'] or 'Geral'}</b>\n"
                f"   {_barra(pct, 8)}\n"
                f"   {_brl_r(gasto)} / {_brl_r(lim)}"
            )

        enviar_mensagem(chat_id, "\n".join(linhas))
    except Exception as e:
        import traceback
        log.error("[Telegram] cmd_orcamento erro: %s\n%s", e, traceback.format_exc())
        enviar_mensagem(chat_id, f"❌ Erro ao buscar orçamentos: {type(e).__name__}")


def cmd_alertas(chat_id: str, uid: int) -> None:
    try:
        with get_db_connection() as conn:
            cfg = conn.execute(
                "SELECT * FROM telegram_usuarios WHERE chat_id=? AND ativo=1",
                (str(chat_id),)
            ).fetchone()
        if not cfg:
            enviar_mensagem(chat_id, "❌ Chat não vinculado.")
            return
        s = lambda v: "✅" if v else "❌"
        enviar_mensagem(chat_id, (
            "🔔 <b>Configurações de alertas</b>\n\n"
            f"{s(cfg['notif_vencimentos'])} Lembretes de vencimento\n"
            f"{s(cfg['notif_orcamento'])} Alerta de orçamento\n"
            f"{s(cfg['notif_semanal'])} Resumo semanal (segunda)\n"
            f"{s(cfg['notif_lancamento'])} Confirmação de lançamento\n\n"
            "Para alterar, acesse <b>Configurações → Telegram</b> no app."
        ))
    except Exception as e:
        enviar_mensagem(chat_id, "❌ Erro ao buscar configurações.")


def cmd_extrato(chat_id: str, uid: int, args: str = "") -> None:
    """TG-004: últimas N transações (padrão 7, max 15)."""
    try:
        n = min(int(args.strip()) if args.strip().isdigit() else 7, 15)
        with get_db_connection() as conn:
            rows = conn.execute(
                """SELECT l.descricao, l.valor, l.data_competencia, c.nome AS cat
                   FROM lancamentos l
                   LEFT JOIN categorias c ON c.id = l.id_categoria
                   WHERE l.usuario_id=?
                   ORDER BY date(COALESCE(l.data_pagamento,l.data_competencia)) DESC
                   LIMIT ?""", (uid, n)
            ).fetchall()
        if not rows:
            enviar_mensagem(chat_id, "📋 Nenhum lançamento encontrado.")
            return
        linhas = [f"📋 <b>Últimos {n} lançamentos</b>\n"]
        for r in rows:
            emoji = "📤" if r["valor"] < 0 else "📥"
            linhas.append(f"{emoji} {(r['data_competencia'] or '')[:10]} · {(r['descricao'] or '')[:25]} · <b>{_brl(abs(r['valor']))}</b>")
        enviar_mensagem(chat_id, "\n".join(linhas))
    except Exception as e:
        log.error("[Telegram] cmd_extrato: %s", e)
        enviar_mensagem(chat_id, "❌ Erro ao buscar extrato.")


def cmd_categorias(chat_id: str, uid: int) -> None:
    """TG-010: lista categorias com gasto do mês atual."""
    try:
        mes_ym = date.today().strftime("%Y-%m")
        with get_db_connection() as conn:
            rows = conn.execute(
                """SELECT c.nome,
                          ABS(COALESCE((
                              SELECT SUM(l.valor) FROM lancamentos l
                              WHERE l.id_categoria=c.id AND l.usuario_id=c.usuario_id
                              AND strftime('%Y-%m', COALESCE(l.data_pagamento,l.data_competencia))=?
                              AND l.valor<0
                          ), 0)) AS gasto_cent,
                          COALESCE((
                              SELECT o.valor FROM orcamentos o
                              WHERE o.id_categoria=c.id AND o.usuario_id=c.usuario_id AND o.ano_mes=?
                          ), 0) AS orc_cent
                   FROM categorias c
                   WHERE c.usuario_id=? AND c.ativo=1 AND c.tipo='Despesa'
                   ORDER BY gasto_cent DESC LIMIT 12""",
                (mes_ym, mes_ym, uid)
            ).fetchall()
        if not rows:
            enviar_mensagem(chat_id, "📂 Nenhuma categoria encontrada.")
            return
        linhas = [f"📂 <b>Categorias — {mes_ym}</b>\n"]
        for r in rows:
            gasto = float(r["gasto_cent"]) / 100
            orc = float(r["orc_cent"]) / 100
            if orc > 0:
                pct = min(gasto / orc * 100, 100)
                status = "🔴" if pct >= 100 else "🟠" if pct >= 80 else "🟢"
                linhas.append(f"{status} {r['nome']}: {_barra(pct, 7)} {_brl_r(gasto)} / {_brl_r(orc)}")
            elif gasto > 0:
                linhas.append(f"⚪ {r['nome']}: {_brl_r(gasto)}")
        enviar_mensagem(chat_id, "\n".join(linhas))
    except Exception as e:
        log.error("[Telegram] cmd_categorias: %s", e)
        enviar_mensagem(chat_id, "❌ Erro ao buscar categorias.")


def _html_para_texto(html: str) -> str:
    """TG-001: converte HTML simples para texto do Telegram."""
    import re as _re
    txt = _re.sub(r"<b>(.*?)</b>", r"\1", html, flags=_re.IGNORECASE | _re.DOTALL)
    txt = _re.sub(r"<i>(.*?)</i>", r"\1", txt, flags=_re.IGNORECASE | _re.DOTALL)
    txt = _re.sub(r"<br\s*/?>", "\n", txt, flags=_re.IGNORECASE)
    txt = _re.sub(r"<hr[^>]*>", "\n" + "─" * 20 + "\n", txt, flags=_re.IGNORECASE)
    txt = _re.sub(r"<[^>]+>", "", txt)
    return txt.strip()[:3800]  # Telegram: limite de 4096 chars


def _get_cfg_usuario(conn, uid: int) -> dict:
    """Retorna config do usuário para uso no Telegram."""
    try:
        from database import _ensure_user_config
        return _ensure_user_config(conn, uid)
    except Exception:
        return {}


def cmd_ia(chat_id: str, uid: int, pergunta: str) -> None:
    """TG-001: assistente IA disponível pelo Telegram."""
    if not pergunta.strip():
        enviar_mensagem(chat_id, (
            "💬 <b>Assistente IA</b>\n\n"
            "Use: <code>/ia &lt;pergunta&gt;</code>\n\n"
            "Exemplos:\n"
            "• <code>/ia quanto gastei em alimentação?</code>\n"
            "• <code>/ia como está minha reserva de emergência?</code>\n"
            "• <code>/ia estourei o orçamento esse mês?</code>\n\n"
            "Ou <b>escreva livremente</b> para lançar gastos:\n"
            "<code>gastei 45 reais no mercado</code>"
        ))
        return
    enviar_mensagem(chat_id, "🤔 Consultando o assistente...")
    try:
        from blueprints.ai_services import build_ai_snapshot, gerar_resposta_assistente
        from common import _visao_where
        with get_db_connection() as conn:
            cfg = _get_cfg_usuario(conn, uid)
            mes = date.today().strftime("%Y-%m")
            _, _, modo_casa, casa_id = _visao_where(conn, uid)
            snapshot = build_ai_snapshot(conn, uid, mes, cfg, casa_id if modo_casa else None)
            resultado = gerar_resposta_assistente(pergunta, snapshot, cfg, conn=conn, uid=uid)
        resposta = _html_para_texto(resultado["resposta"])
        enviar_mensagem(chat_id, resposta)
    except Exception as e:
        log.error("[Telegram] cmd_ia: %s", e)
        enviar_mensagem(chat_id, "❌ Erro ao consultar o assistente. Verifique se a IA está configurada.")


def _e_pergunta(texto: str) -> bool:
    """TG-002: detecta se texto livre é pergunta (→ IA) ou lançamento."""
    t = texto.lower().strip()
    interrogativas = ("qual", "quanto", "quando", "como", "onde", "por que", "o que", "me mostra", "me diz")
    verbos_consulta = ("mostra", "lista", "ver", "saldo", "resumo", "extrato", "quanto tenho", "como estou")
    tem_numero = bool(re.search(r"\d", t))
    if t.endswith("?"): return True
    if any(t.startswith(i) for i in interrogativas): return True
    if any(v in t for v in verbos_consulta) and not tem_numero: return True
    return False


def _processar_callback(cb: dict) -> None:
    """TG-003: processa callbacks de inline keyboard (confirmação de lançamento)."""
    chat_id = str((cb.get("message") or {}).get("chat", {}).get("id", ""))
    data = cb.get("data", "")
    callback_query_id = cb.get("id", "")

    # Responder ao callback para remover o "loading" do botão
    _api("answerCallbackQuery", callback_query_id=callback_query_id)

    if data.startswith("confirm_lancar:"):
        temp_id = data.split(":", 1)[1]
        pendente = _pendentes_confirmacao.pop(temp_id, None)
        if not pendente:
            enviar_mensagem(chat_id, "⚠️ Confirmação expirada. Use /lancar novamente.")
            return
        try:
            from blueprints.common import _inserir_lancamento
            uid = pendente["uid"]
            with get_db_connection() as conn:
                _inserir_lancamento(
                    conn, uid, pendente["valor"], pendente["descricao"], None,
                    pendente["cat_id"], None, pendente["meio"], pendente["data"],
                    None, None, "SIM", 0
                )
                conn.commit()
            tipo = "📥 Receita" if pendente["valor"] > 0 else "📤 Despesa"
            enviar_mensagem(chat_id, (
                f"✅ <b>Lançamento registrado!</b>\n\n"
                f"{tipo}: <b>{_brl_r(abs(pendente['valor'])/100)}</b>\n"
                f"📝 {pendente['descricao']}\n"
                f"📅 {pendente['data']}"
            ))
        except Exception as e:
            log.error("[Telegram] confirm_lancar: %s", e)
            enviar_mensagem(chat_id, "❌ Erro ao salvar lançamento.")

    elif data.startswith("cancel_lancar:"):
        temp_id = data.split(":", 1)[1]
        _pendentes_confirmacao.pop(temp_id, None)
        enviar_mensagem(chat_id, "❌ Lançamento cancelado.")


def cmd_ajuda(chat_id: str, uid: Optional[int]) -> None:
    vinculado = "✅ Conta vinculada" if uid else "⚠️ <i>Conta não vinculada — use /vincular</i>"
    enviar_mensagem(chat_id, (
        f"💰 <b>FinançasPro Bot {APP_VERSION}</b>\n{vinculado}\n\n"
        "<b>🤖 Inteligência Artificial (NOVO v42)</b>\n"
        "/ia &lt;pergunta&gt; — Pergunte ao assistente\n"
        "  Ex: <code>/ia quanto gastei em alimentação?</code>\n\n"
        "<b>💳 Consultas</b>\n"
        "/saldo — Saldo de todas as contas\n"
        "/resumo [mes] — Resumo financeiro (ex: /resumo 2026-01)\n"
        "/extrato [n] — Últimas n transações (ex: /extrato 10)\n"
        "/categorias — Gastos por categoria\n"
        "/pendentes — Pagamentos pendentes\n"
        "/metas — Progresso das metas\n"
        "/orcamento — Status do orçamento\n\n"
        "<b>✍️ Lançamentos</b>\n"
        "/lancar &lt;texto&gt; — Registrar lançamento (com confirmação)\n"
        "  Ex: <code>/lancar paguei 45 no mercado</code>\n\n"
        "<b>📂 Importação</b>\n"
        "Envie um arquivo CSV, OFX ou OFC diretamente no chat.\n\n"
        "<b>⚙️ Configurações</b>\n"
        "/alertas — Ver configurações de notificação\n"
        "/vincular &lt;código&gt; — Vincular conta\n\n"
        "<b>💡 Dica:</b> Escreva livremente para lançar gastos ou fazer perguntas!\n"
        "  Ex: <code>gastei 30 reais no almoço</code> ou <code>qual meu saldo?</code>"
    ))


# ── v35: Handler de documentos (fatura / extrato) ───────────────────────────

_EXTS_SUPORTADAS = {".csv", ".ofx", ".ofc", ".pdf", ".xlsx", ".xls"}


def _processar_documento(chat_id: str, uid: int, doc: dict) -> None:
    """
    Recebe um documento enviado pelo usuário no Telegram e tenta importar
    como fatura de cartão ou extrato bancário.
    v35: suporte a CSV, OFX, PDF (via /importar do app).
    """
    import os, tempfile, hashlib

    file_name = (doc.get("file_name") or "arquivo").lower()
    mime_type = (doc.get("mime_type") or "").lower()
    file_id = doc.get("file_id", "")

    # Verificar extensão suportada
    ext = ""
    for e in _EXTS_SUPORTADAS:
        if file_name.endswith(e):
            ext = e
            break
    if not ext:
        # Tentar via mime_type
        if "csv" in mime_type: ext = ".csv"
        elif "ofx" in mime_type or "ofc" in mime_type: ext = ".ofx"
        elif "pdf" in mime_type: ext = ".pdf"
        else:
            enviar_mensagem(chat_id, (
                "⚠️ Formato de arquivo não suportado.\n\n"
                "Formatos aceitos: <b>CSV, OFX, OFC, PDF, XLSX</b>\n\n"
                "💡 Para importar sua fatura ou extrato, envie o arquivo diretamente neste chat."
            ))
            return

    if not TELEGRAM_BOT_TOKEN:
        enviar_mensagem(chat_id, "❌ Bot não configurado no servidor.")
        return

    try:
        # 1. Obter URL do arquivo
        r = _req.get(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getFile",
            params={"file_id": file_id}, timeout=10
        )
        result = r.json().get("result", {})
        file_path_tg = result.get("file_path", "")
        if not file_path_tg:
            enviar_mensagem(chat_id, "❌ Não foi possível obter o arquivo do Telegram.")
            return

        file_url = f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{file_path_tg}"

        # 2. Baixar o arquivo
        resp = _req.get(file_url, timeout=30)
        if resp.status_code != 200:
            enviar_mensagem(chat_id, f"❌ Erro ao baixar arquivo (HTTP {resp.status_code}).")
            return

        conteudo = resp.content
        tamanho_kb = len(conteudo) / 1024

        if tamanho_kb > 8 * 1024:  # 8MB
            enviar_mensagem(chat_id, "⚠️ Arquivo muito grande (máx 8 MB).")
            return

        # 3. Salvar em arquivo temporário e chamar importação
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
            tmp.write(conteudo)
            tmp_path = tmp.name

        try:
            resultado = _importar_arquivo_via_telegram(tmp_path, ext, uid, file_name)
        finally:
            try:
                os.unlink(tmp_path)
            except Exception:
                pass

        if resultado.get("ok"):
            qtd = resultado.get("novos", 0)
            enviados_app = resultado.get("link_app", "")
            msg = (
                f"✅ <b>Arquivo recebido: {file_name}</b>\n\n"
                f"📊 Transações encontradas: <b>{resultado.get('total', 0)}</b>\n"
                f"✨ Novas para importar: <b>{qtd}</b>\n"
                f"🔄 Duplicadas ignoradas: <b>{resultado.get('duplicadas', 0)}</b>\n\n"
            )
            if qtd > 0:
                msg += "Para revisar e confirmar, acesse <b>Menú → Importar → Revisar</b> no app."
            else:
                msg += "ℹ️ Todas as transações já estavam importadas."
            enviar_mensagem(chat_id, msg)
        else:
            enviar_mensagem(chat_id, (
                f"❌ <b>Erro ao processar o arquivo</b>\n\n"
                f"{resultado.get('erro', 'Erro desconhecido')}\n\n"
                "Tente exportar o extrato em formato CSV do seu banco e reenviar."
            ))

    except Exception as e:
        log.error("[Telegram] _processar_documento: %s", e)
        enviar_mensagem(chat_id, f"❌ Erro interno ao processar arquivo: {type(e).__name__}")


def _importar_arquivo_via_telegram(tmp_path: str, ext: str, uid: int, nome_original: str) -> dict:
    """
    Tenta parsear o arquivo e inserir transações na fila de importação.
    Suporta CSV (genérico) e OFX.
    v35: importação via extrato_itens (mesma fila do app web).
    """
    import csv

    rows_parsed = []

    try:
        if ext in (".csv", ".xlsx", ".xls"):
            # Tentar ler como CSV
            with open(tmp_path, "r", encoding="utf-8-sig", errors="replace") as f:
                # Detectar delimitador
                sample = f.read(2048)
                f.seek(0)
                dialect = csv.Sniffer().sniff(sample, delimiters=";,\t|")
                reader = csv.DictReader(f, dialect=dialect)
                for row in reader:
                    rows_parsed.append(dict(row))

        elif ext in (".ofx", ".ofc"):
            # Parser OFX simples
            with open(tmp_path, "r", encoding="latin-1", errors="replace") as f:
                content = f.read()
            rows_parsed = _parse_ofx_simples(content)

        elif ext == ".pdf":
            return {"ok": False, "erro": (
                "Importação de PDF não é automática via Telegram.\n"
                "Por favor, exporte o extrato em <b>CSV ou OFX</b> no seu banco "
                "e reenvie o arquivo."
            )}

    except Exception as e:
        return {"ok": False, "erro": f"Erro ao ler arquivo: {e}"}

    if not rows_parsed:
        return {"ok": False, "erro": "Arquivo vazio ou formato não reconhecido."}

    # Tentar mapear colunas comuns de CSV bancário brasileiro
    total = 0
    novos = 0
    duplicadas = 0
    erros_parse = 0

    import hashlib
    from datetime import date as _date

    with get_db_connection() as conn:
        # Criar importação
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS importacoes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER NOT NULL,
                    nome_arquivo TEXT,
                    criado_em TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
        except Exception:
            pass

        conn.execute(
            "INSERT INTO importacoes (usuario_id, nome_arquivo) VALUES (?, ?)",
            (uid, nome_original)
        )
        importacao_id = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]

        for row in rows_parsed:
            try:
                # Mapear colunas (varios formatos brasileiros)
                data = _mapear_data(row)
                descricao = _mapear_descricao(row)
                valor_str = _mapear_valor(row)
                if not data or not descricao or valor_str is None:
                    erros_parse += 1
                    continue

                try:
                    valor_cent = int(round(float(str(valor_str).replace(".","").replace(",",".")) * 100))
                except Exception:
                    erros_parse += 1
                    continue

                total += 1
                # FIX ERRO-010: SHA-256 em vez de MD5 (MD5 é criptograficamente inseguro)
                fp = hashlib.sha256(f"{uid}|{data}|{descricao}|{valor_cent}".encode()).hexdigest()[:32]

                # Verificar duplicata
                existe = conn.execute(
                    "SELECT id FROM extrato_itens WHERE usuario_id=? AND fingerprint=?",
                    (uid, fp)
                ).fetchone()
                if existe:
                    duplicadas += 1
                    continue

                conn.execute(
                    "INSERT INTO extrato_itens (usuario_id, importacao_id, data, descricao, valor, fingerprint) "
                    "VALUES (?,?,?,?,?,?)",
                    (uid, importacao_id, data, descricao[:200], valor_cent, fp)
                )
                novos += 1

            except Exception:
                erros_parse += 1

        conn.commit()

    return {"ok": True, "total": total, "novos": novos, "duplicadas": duplicadas}


def _mapear_data(row: dict) -> str:
    """Tenta extrair data de colunas comuns de CSV brasileiro."""
    import re
    for col in ["data", "Data", "DATA", "date", "Date", "Lançamento", "Data lançamento",
                "DataTransacao", "data_transacao", "Data Compra", "Data Transação"]:
        v = row.get(col, "")
        if v:
            # dd/mm/yyyy
            m = re.match(r"(\d{2})/(\d{2})/(\d{4})", str(v).strip())
            if m: return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
            # yyyy-mm-dd
            m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(v).strip())
            if m: return str(v).strip()[:10]
    return ""


def _mapear_descricao(row: dict) -> str:
    for col in ["descricao", "Descrição", "Descricao", "DESCRICAO", "Histórico",
                "historico", "Memo", "memo", "Estabelecimento", "Comercio",
                "Nome do estabelecimento", "description", "Description"]:
        v = row.get(col, "")
        if v: return str(v).strip()[:200]
    # fallback: primeira coluna str com >3 chars
    for v in row.values():
        s = str(v or "").strip()
        if len(s) > 3 and not s.replace(",","").replace(".","").replace("-","").isdigit():
            return s[:200]
    return ""


def _mapear_valor(row: dict):
    for col in ["valor", "Valor", "VALOR", "amount", "Amount", "Montante",
                "Crédito", "Débito", "credito", "debito", "Valor (R$)",
                "Valor Transação", "ValorTransacao"]:
        v = row.get(col, "")
        if v and str(v).strip() not in ("", "-", "0"):
            return str(v).strip().replace("R$", "").replace(" ", "")
    return None


def _parse_ofx_simples(content: str) -> list:
    """Parser OFX simples (sem biblioteca externa)."""
    import re
    rows = []
    transactions = re.findall(r"<STMTTRN>(.*?)</STMTTRN>", content, re.DOTALL | re.IGNORECASE)
    for t in transactions:
        data_m = re.search(r"<DTPOSTED>(\d{8})", t, re.IGNORECASE)
        valor_m = re.search(r"<TRNAMT>([\-\d.,]+)", t, re.IGNORECASE)
        memo_m  = re.search(r"<MEMO>(.*?)(?:<|\n)", t, re.IGNORECASE)
        name_m  = re.search(r"<NAME>(.*?)(?:<|\n)", t, re.IGNORECASE)
        if data_m and valor_m:
            d = data_m.group(1)
            rows.append({
                "data": f"{d[:4]}-{d[4:6]}-{d[6:8]}",
                "descricao": (memo_m.group(1) if memo_m else (name_m.group(1) if name_m else "OFX")).strip(),
                "valor": valor_m.group(1).replace(",", "."),
            })
    return rows


# ── Dispatcher principal ────────────────────────────────────────────────

def processar_update(update: dict) -> None:
    """Processa um update recebido do Telegram.
    v42: rate limiting, callback_query, texto livre inteligente, novos comandos.
    """
    # TG-003: handler de callback_query (confirmação inline)
    cb = update.get("callback_query")
    if cb:
        try:
            _processar_callback(cb)
        except Exception as e:
            log.error("[Telegram] callback_query error: %s", e)
        return

    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return

    chat_id = str(msg["chat"]["id"])

    # TG-009: rate limiting
    if not _verificar_rate_limit(chat_id):
        return  # silenciosamente ignorar flood

    # ── v35: Handler de documentos (fatura/extrato) ───────────────────────────
    doc = msg.get("document")
    if doc:
        uid = _get_usuario_id(chat_id)
        if not uid:
            enviar_mensagem(chat_id, (
                "🔒 Você precisa vincular sua conta antes de enviar arquivos.\n"
                "Use /start para ver as instruções."
            ))
            return
        _processar_documento(chat_id, uid, doc)
        return

    texto_raw = (msg.get("text") or "").strip()
    if not texto_raw:
        return

    uid = _get_usuario_id(chat_id)

    # Registrar último comando
    try:
        with get_db_connection() as conn:
            conn.execute(
                """UPDATE telegram_usuarios
                   SET ultimo_comando=?, ultimo_comando_em=datetime('now')
                   WHERE chat_id=?""",
                (texto_raw[:100], chat_id)
            )
            conn.commit()
    except Exception:
        pass

    # Parsear comando
    if texto_raw.startswith("/"):
        partes = texto_raw.lstrip("/").split(None, 1)
        cmd = partes[0].lower().split("@")[0]  # ignora @nomebot
        args = partes[1] if len(partes) > 1 else ""
    else:
        # TG-002: texto livre → detectar se é pergunta (→ IA) ou lançamento
        if uid:
            if _e_pergunta(texto_raw):
                cmd, args = "ia", texto_raw
            else:
                cmd, args = "lancar", texto_raw
        else:
            cmd, args = "start", ""

    # Checar autenticação para comandos protegidos
    cmds_publicos = {"start", "vincular", "ajuda", "help"}
    if cmd not in cmds_publicos and not uid:
        enviar_mensagem(chat_id, (
            "🔒 Você precisa vincular sua conta primeiro.\n"
            "Use /start para ver as instruções."
        ))
        return

    # Dispatch
    dispatch = {
        "start":       lambda: cmd_start(chat_id, uid, args),
        "vincular":    lambda: cmd_vincular(chat_id, uid, args),
        "saldo":       lambda: cmd_saldo(chat_id, uid),
        "resumo":      lambda: cmd_resumo(chat_id, uid, args),        # TG-007: args = mês
        "extrato":     lambda: cmd_extrato(chat_id, uid, args),       # TG-004
        "categorias":  lambda: cmd_categorias(chat_id, uid),          # TG-010
        "ia":          lambda: cmd_ia(chat_id, uid, args),            # TG-001
        "perguntar":   lambda: cmd_ia(chat_id, uid, args),            # alias
        "lancar":      lambda: cmd_lancar(chat_id, uid, args),
        "pendentes":   lambda: cmd_pendentes(chat_id, uid),
        "metas":       lambda: cmd_metas(chat_id, uid),
        "orcamento":   lambda: cmd_orcamento(chat_id, uid),
        "alertas":     lambda: cmd_alertas(chat_id, uid),
        "ajuda":       lambda: cmd_ajuda(chat_id, uid),
        "help":        lambda: cmd_ajuda(chat_id, uid),
    }
    handler = dispatch.get(cmd)
    if handler:
        try:
            handler()
        except Exception as e:
            log.error("[Telegram] Erro no handler %s: %s", cmd, e)
            enviar_mensagem(chat_id, "❌ Erro interno. Tente novamente em instantes.")
    else:
        if uid:
            enviar_mensagem(chat_id, f"❓ Comando /{cmd} não reconhecido. Use /ajuda.")


# ── Rotas Flask ───────────────────────────────────────────────────────────────

@bp.route("/telegram/webhook", methods=["POST"])
def webhook():
    """Endpoint que o Telegram chama a cada mensagem recebida."""
    # Verificar secret token
    # FIX SEC-007: se TELEGRAM_WEBHOOK_SECRET não estiver configurado, rejeita
    # qualquer request para evitar que endpoints fiquem abertos sem autenticação.
    secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if not TELEGRAM_WEBHOOK_SECRET:
        log.warning("[Telegram] Webhook recebido mas TELEGRAM_WEBHOOK_SECRET não configurado — rejeitando.")
        return jsonify({"ok": False, "error": "Webhook não autenticado"}), 403
    if secret != TELEGRAM_WEBHOOK_SECRET:
        return jsonify({"ok": False}), 403

    try:
        update = request.get_json(force=True, silent=True) or {}
        processar_update(update)
    except Exception as e:
        log.error("[Telegram] Erro no webhook: %s", e)

    return jsonify({"ok": True})


@bp.route("/telegram/registrar-webhook", methods=["POST"])
@login_required
def api_registrar_webhook():
    """Registra o webhook do bot no Telegram (chamado pelo painel — admin only)."""
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Acesso restrito ao administrador."}), 403
    result = registrar_webhook()
    return jsonify(result)


@bp.route("/telegram/registrar-comandos", methods=["POST"])
@login_required
def api_registrar_comandos():
    """TG-CMDS-001 v44: Registra/atualiza atalhos de comandos no Telegram (admin only)."""
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Acesso restrito ao administrador."}), 403
    try:
        _registrar_comandos_bot()
        return jsonify({"ok": True, "message": "Comandos registrados com sucesso"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500





@bp.route("/telegram/status")
@login_required
def api_status():
    """Retorna info do bot e vinculações do usuário."""
    uid = int(current_user.id)
    bot_ok = bool(TELEGRAM_BOT_TOKEN)
    with get_db_connection() as conn:
        chats = [dict(r) for r in conn.execute(
            "SELECT chat_id, vinculado_em, notif_vencimentos, notif_semanal, notif_lancamento FROM telegram_usuarios WHERE usuario_id=? AND ativo=1",
            (uid,)
        ).fetchall()]
        # Info do bot
        bot_info = {}
        if bot_ok:
            try:
                r = _api("getMe")
                bot_info = r.get("result", {})
            except Exception:
                pass
    return jsonify({"bot_ok": bot_ok, "bot_info": bot_info, "chats": chats})


@bp.route("/api/telegram/gerar-codigo", methods=["POST"])
@login_required
def api_gerar_codigo():
    """Gera um código temporário de vinculação (válido por 10 minutos).
    TG-005: retorna deep_link para vinculação em 1 clique."""
    uid = int(current_user.id)
    codigo = secrets.token_hex(4).upper()
    try:
        with get_db_connection() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS telegram_codigos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER NOT NULL,
                    codigo TEXT NOT NULL UNIQUE,
                    usado INTEGER DEFAULT 0,
                    criado_em TEXT NOT NULL DEFAULT (datetime('now')),
                    FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
                )
            """)
            conn.execute(
                "UPDATE telegram_codigos SET usado=1 WHERE usuario_id=? AND usado=0",
                (uid,)
            )
            conn.execute(
                "INSERT INTO telegram_codigos (usuario_id, codigo) VALUES (?,?)",
                (uid, codigo)
            )
            conn.commit()

        # TG-005: gerar deep link t.me/BOT_USERNAME?start=CODIGO
        bot_username = os.getenv("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
        deep_link = f"https://t.me/{bot_username}?start={codigo}" if bot_username else None

        return jsonify({"ok": True, "codigo": codigo, "deep_link": deep_link})
    except Exception as e:
        return jsonify({"ok": False, "erro": str(e)}), 500


@bp.route("/api/telegram/desvincular", methods=["POST"])
@login_required
def api_desvincular():
    """Desvincula todos os chats do usuário."""
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    chat_id = data.get("chat_id")
    with get_db_connection() as conn:
        if chat_id:
            conn.execute(
                "UPDATE telegram_usuarios SET ativo=0 WHERE chat_id=? AND usuario_id=?",
                (str(chat_id), uid)
            )
        else:
            conn.execute("UPDATE telegram_usuarios SET ativo=0 WHERE usuario_id=?", (uid,))
        conn.commit()
    return jsonify({"ok": True})


@bp.route("/api/telegram/notificacoes", methods=["POST"])
@login_required
def api_config_notificacoes():
    """Atualiza preferências de notificação do Telegram."""
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    chat_id = data.get("chat_id")
    if not chat_id:
        return jsonify({"ok": False, "erro": "chat_id obrigatório"}), 400
    cols = ["notif_vencimentos", "notif_orcamento", "notif_semanal", "notif_lancamento"]
    sets = ", ".join(f"{c}=?" for c in cols)
    vals = [int(bool(data.get(c, 1))) for c in cols]
    with get_db_connection() as conn:
        conn.execute(
            f"UPDATE telegram_usuarios SET {sets} WHERE chat_id=? AND usuario_id=?",
            vals + [str(chat_id), uid]
        )
        conn.commit()
    return jsonify({"ok": True})


# ── Notificações proativas (chamadas pelo scheduler) ─────────────────────────

def notificar_vencimentos_telegram() -> None:
    """Envia alertas de vencimento via Telegram."""
    if not TELEGRAM_BOT_TOKEN:
        return
    hoje = date.today().isoformat()
    from datetime import timedelta
    em3 = (date.today() + timedelta(days=3)).isoformat()
    try:
        with get_db_connection() as conn:
            links = conn.execute(
                "SELECT usuario_id, chat_id FROM telegram_usuarios WHERE ativo=1 AND notif_vencimentos=1"
            ).fetchall()
            for link in links:
                uid, chat_id = link["usuario_id"], link["chat_id"]
                pend = conn.execute(
                    """SELECT descricao, valor, vencimento FROM lancamentos
                       WHERE usuario_id=? AND COALESCE(realizado,'SIM')='NAO'
                         AND vencimento BETWEEN ? AND ?
                       ORDER BY vencimento ASC LIMIT 5""",
                    (uid, hoje, em3)
                ).fetchall()
                if not pend:
                    continue
                linhas = ["⏰ <b>Vencimentos próximos</b>\n"]
                for p in pend:
                    v = abs(float(p["valor"] or 0) / 100)
                    emoji = "🔴" if p["vencimento"] <= hoje else "🟡"
                    linhas.append(f"{emoji} {p['descricao'][:30]} — {_brl_r(v)} · {p['vencimento']}")
                enviar_mensagem(chat_id, "\n".join(linhas))
    except Exception as e:
        log.error("[Telegram] notificar_vencimentos: %s", e)


def notificar_resumo_semanal_telegram() -> None:
    """Envia resumo semanal via Telegram. TG-008: só executa às segundas-feiras."""
    if not TELEGRAM_BOT_TOKEN:
        return
    # TG-008: guard — segunda-feira = weekday() == 0
    if date.today().weekday() != 0:
        return
    from datetime import timedelta
    hoje = date.today()
    fim = (hoje - timedelta(days=1)).isoformat()
    inicio = (hoje - timedelta(days=7)).isoformat()
    try:
        with get_db_connection() as conn:
            links = conn.execute(
                "SELECT usuario_id, chat_id FROM telegram_usuarios WHERE ativo=1 AND notif_semanal=1"
            ).fetchall()
            for link in links:
                uid, chat_id = link["usuario_id"], link["chat_id"]
                row = conn.execute(
                    """SELECT
                        COALESCE(SUM(CASE WHEN valor>0 THEN valor ELSE 0 END),0)/100.0 AS rec,
                        COALESCE(SUM(CASE WHEN valor<0 THEN ABS(valor) ELSE 0 END),0)/100.0 AS desp
                       FROM lancamentos
                       WHERE usuario_id=?
                         AND data_competencia BETWEEN ? AND ?""",
                    (uid, inicio, fim)
                ).fetchone()
                if not row or (row["rec"] == 0 and row["desp"] == 0):
                    continue
                saldo = row["rec"] - row["desp"]
                enviar_mensagem(chat_id, (
                    f"📅 <b>Resumo da semana</b> ({inicio} → {fim})\n\n"
                    f"📥 Receitas:  {_brl_r(row['rec'])}\n"
                    f"📤 Despesas:  {_brl_r(row['desp'])}\n"
                    f"{'📈' if saldo>=0 else '📉'} Saldo:     {_brl_r(saldo)}\n\n"
                    "Use /resumo para ver o mês completo."
                ))
    except Exception as e:
        log.error("[Telegram] notificar_resumo_semanal: %s", e)


def notificar_orcamento_telegram(usuario_id: int, categoria: str, pct: float) -> None:
    """Envia alerta quando orçamento de uma categoria ultrapassa o limite."""
    if not TELEGRAM_BOT_TOKEN:
        return
    try:
        with get_db_connection() as conn:
            chats = conn.execute(
                "SELECT chat_id FROM telegram_usuarios WHERE usuario_id=? AND ativo=1 AND notif_orcamento=1",
                (usuario_id,)
            ).fetchall()
        for c in chats:
            enviar_mensagem(c["chat_id"], (
                f"⚠️ <b>Alerta de orçamento!</b>\n\n"
                f"Categoria <b>{categoria}</b> atingiu <b>{pct:.0f}%</b> do limite.\n"
                "Use /orcamento para ver o status completo."
            ))
    except Exception as e:
        log.error("[Telegram] notificar_orcamento: %s", e)


@bp.route("/telegram/configurar")
@login_required
def pagina_configurar():
    """Página de configuração do Telegram integrada ao sistema."""
    # BUG-004 v45: era id=1 hardcoded, agora usa current_user.is_admin
    is_admin = bool(current_user.is_admin)
    from flask import render_template
    return render_template("telegram_config.html", is_admin=is_admin, app_version=APP_VERSION)
