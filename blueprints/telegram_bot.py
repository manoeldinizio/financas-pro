"""
FinançasPro v28+ — Integração com Telegram Bot

Comandos disponíveis:
  /start         — Apresentação e instruções de vinculação
  /vincular XXXX — Vincula o Telegram à conta do sistema via código
  /saldo         — Posição consolidada de tesouraria
  /resumo        — Fechamento executivo do mês atual
  /lancar <texto>— Registro de transação via Inteligência Artificial
  /pendentes     — Listagem de obrigações a pagar
  /metas         — Acompanhamento de objetivos estratégicos
  /orcamento     — Auditoria do teto orçamentário mensal
  /alertas       — Configuração de notificações do sistema
  /ajuda         — Painel de comandos

Notificações automáticas (via scheduler):
  - Alertas de vencimento (dia atual / próximos 3 dias)
  - Aviso de pressão orçamentária
  - Balanço financeiro semanal (segunda-feira)
  - Confirmação de registro (opcional)
"""
from __future__ import annotations


import hashlib
import hmac
import json
import logging
import os
import re

_log = logging.getLogger(__name__)
import secrets
import sqlite3
from datetime import date, datetime
from typing import Optional, List

import requests as _req  # noqa: F401
requests = _req  # BUG-MEDIUM-008 FIX: alias compatível com código que usa 'requests' diretamente
from flask import Blueprint, jsonify, request, url_for
from flask_login import current_user, login_required
from services_v21_additions import construir_linhas_meta_texto

from database import get_db_connection
from common import _lancamentos_sql_ctx
from flow_utils import criar_recorrencia, dia_referencia_para_recorrencia
from financial_queries import resumo_fluxo_mes, top_categorias_despesa, transacoes_recentes, resumo_fluxo_intervalo
from settings import TELEGRAM_BOT_TOKEN, TELEGRAM_WEBHOOK_SECRET, APP_BASE_URL, APP_VERSION

bp = Blueprint("telegram_bot", __name__)

# TG-009: rate limiting em memória {chat_id: [timestamps]}
_tg_rate_limit: dict = {}
_RATE_LIMIT_MAX = 20  # mensagens por minuto


def _verificar_rate_limit(chat_id: str) -> bool:
    """Retorna False se o chat_id excedeu o limite de mensagens."""
    import time
    agora = time.time()
    janela = [t for t in _tg_rate_limit.get(chat_id, []) if agora - t < 60]
    
    if len(janela) >= _RATE_LIMIT_MAX:
        return False
        
    _tg_rate_limit[chat_id] = janela + [agora]
    return True


# ── Helpers de envio ─────────────────────────────────────────────────────────

def _api(method: str, **kwargs) -> dict:
    """Chama um método da Bot API do Telegram."""
    if not TELEGRAM_BOT_TOKEN:
        return {}
        
    try:
        r = _req.post(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}",
            json=kwargs, 
            timeout=10
        )
        return r.json()
    except (_req.exceptions.RequestException, ConnectionError, TimeoutError, json.JSONDecodeError, ValueError, TypeError) as e:
        _log.warning('[telegram_bot] Erro em return r.json(): %s', e)
        _log.error("[Telegram] Erro na chamada %s: %s", method, e)
        return {}


def enviar_mensagem(chat_id: str | int, texto: str, parse_mode: str = "HTML", reply_markup: dict = None) -> bool:
    """Envia mensagem para um chat_id."""
    params = {
        "chat_id": chat_id, 
        "text": texto, 
        "parse_mode": parse_mode
    }
    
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
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as e:
        _log.warning('[telegram_bot] Erro em return ok: %s', e)
        _log.error("[Telegram] enviar_para_usuario erro: %s", e)
        return False


def registrar_webhook() -> dict:
    """Registra o webhook do bot no Telegram e atualiza a lista de comandos."""
    if not TELEGRAM_BOT_TOKEN or not APP_BASE_URL:
        return {"ok": False, "erro": "BOT_TOKEN ou APP_BASE_URL não configurados"}
        
    url = f"{APP_BASE_URL.rstrip('/')}/telegram/webhook"
    resultado = _api("setWebhook", url=url, secret_token=TELEGRAM_WEBHOOK_SECRET or "")
    _registrar_comandos_bot()
    return resultado


def _registrar_comandos_bot() -> None:
    """Registra lista de comandos no Telegram para aparecer no autocomplete."""
    comandos = [
        {"command": "resumo",     "description": "Fechamento executivo do mês atual"},
        {"command": "saldo",      "description": "Posição consolidada de tesouraria"},
        {"command": "extrato",    "description": "Últimas transações no livro caixa"},
        {"command": "categorias", "description": "Auditoria de centros de custo"},
        {"command": "orcamento",  "description": "Monitoramento do teto orçamentário"},
        {"command": "metas",      "description": "Acompanhamento de objetivos estratégicos"},
        {"command": "pendentes",  "description": "Listagem de obrigações a pagar"},
        {"command": "lancar",     "description": "Registro inteligente via IA (Ex: /lancar uber 20)"},
        {"command": "ia",         "description": "Consulta neural avançada (Pergunte qualquer coisa)"},
        {"command": "alertas",    "description": "Gerenciar central de notificações"},
        {"command": "vincular",   "description": "Autorizar dispositivo no sistema"},
        {"command": "ajuda",      "description": "Exibir painel de comandos operacionais"},
    ]
    try:
        _api("setMyCommands", commands=comandos)
    except (requests.exceptions.RequestException, ConnectionError, TimeoutError) as e:
        _log.warning("[Telegram] Falha ao registrar comandos: %s", e)


# ── Formatação ───────────────────────────────────────────────────────────────

def _brl(centavos) -> str:
    try:
        v = float(centavos or 0) / 100
        return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (ValueError, TypeError):
        _log.warning('[telegram_bot] Erro silencioso em: return fR$ {v:,.2f}.replace(,, X).replace(., ,).re')
        return "R$ 0,00"


def _brl_r(reais) -> str:
    try:
        v = float(reais or 0)
        return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    except (ValueError, TypeError):
        _log.warning('[telegram_bot] Erro silencioso em: return fR$ {v:,.2f}.replace(,, X).replace(., ,).re')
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
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, ValueError, TypeError) as _e:
        _log.warning('[telegram_bot] Erro em return int(row[usuario_id]) if row else None: %s', _e)
        _log.warning('[telegram_bot] Erro silenciado (linha ~188): %s', _e)  # auto-logged
        return None


def _kpis_mes(conn, uid: int, mes_ym: str) -> dict:
    """Retorna KPIs do mês: receitas, despesas, saldo."""
    fluxo = resumo_fluxo_mes(conn, uid, mes_ym, contexto='telegram:_kpis_mes')
    receitas = float(fluxo['entradas_cent'] or 0) / 100.0
    despesas = float(fluxo['saidas_cent'] or 0) / 100.0
    return {
        "receitas": receitas,
        "despesas": despesas,
        "saldo": receitas - despesas,
    }


# ── Handlers de comando ──────────────────────────────────────────────────────

def cmd_start(chat_id: str, uid: Optional[int], args: str) -> None:
    if args.strip() and not uid:
        cmd_vincular(chat_id, uid, args.strip())
        return
        
    if uid:
        enviar_mensagem(chat_id, (
            "👋 Olá! Este dispositivo já possui acesso autorizado ao seu perfil no <b>FinançasPro</b>.\n\n"
            "Digite /ajuda para consultar o painel de comandos operacionais."
        ))
        return
        
    enviar_mensagem(chat_id, (
        "🛡️ <b>Bem-vindo ao Assistente Virtual FinançasPro.</b>\n\n"
        "Para iniciar as operações, é necessário validar este dispositivo:\n\n"
        "1️⃣ Acesse a plataforma FinançasPro via navegador\n"
        "2️⃣ Navegue até <b>Configurações → Integração Telegram</b>\n"
        "3️⃣ Gere um Token de Autenticação seguro\n"
        "4️⃣ Retorne aqui e envie: <code>/vincular SEU_TOKEN</code>\n\n"
        "Após a validação, sua conta estará integralmente conectada e protegida. 🚀"
    ))


def cmd_vincular(chat_id: str, uid: Optional[int], args: str) -> None:
    codigo = args.strip()
    if not codigo:
        enviar_mensagem(chat_id, "⚠️ Erro de sintaxe. Utilize: <code>/vincular SEU_TOKEN</code>")
        return
        
    try:
        with get_db_connection() as conn:
            row = conn.execute(
                """SELECT usuario_id FROM telegram_codigos
                   WHERE codigo=? AND usado=0
                   AND criado_em > datetime('now', '-10 minutes')""",
                (codigo,)
            ).fetchone()
            
            if not row:
                enviar_mensagem(chat_id, "❌ Token inválido ou expirado. Por razões de segurança, gere um novo token no seu painel web.")
                return
                
            novo_uid = row["usuario_id"]
            existente = conn.execute("SELECT id FROM telegram_usuarios WHERE chat_id=?", (str(chat_id),)).fetchone()
            
            if existente:
                conn.execute("UPDATE telegram_usuarios SET usuario_id=?, ativo=1 WHERE chat_id=?", (novo_uid, str(chat_id)))
            else:
                conn.execute(
                    "INSERT INTO telegram_usuarios "
                    "(chat_id, usuario_id, ativo, notif_vencimentos, notif_orcamento, notif_semanal, notif_lancamento) "
                    "VALUES (?,?,1,1,1,1,0)",
                    (str(chat_id), novo_uid)
                )
                
            conn.execute("UPDATE telegram_codigos SET usado=1 WHERE codigo=?", (codigo,))
            conn.commit()
            
            u = conn.execute("SELECT nome FROM usuarios WHERE id=?", (novo_uid,)).fetchone()
            nome = u["nome"] if u else "Titular"
            
        enviar_mensagem(chat_id, (
            f"✅ <b>Dispositivo autorizado com sucesso, {nome}!</b>\n\n"
            "O canal criptografado foi estabelecido. Comandos rápidos:\n"
            "🏦 /saldo — Posição de Tesouraria\n"
            "📊 /resumo — Fechamento do Mês\n"
            "✍️ /lancar <texto> — Registro com IA\n"
            "⚙️ /ajuda — Painel de Controle"
        ))
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as e:
        _log.warning('[telegram_bot] Erro em )): %s', e)
        _log.error("[Telegram] cmd_vincular erro: %s", e)
        enviar_mensagem(chat_id, "❌ Falha na autenticação do dispositivo. Tente novamente.")


def cmd_saldo(chat_id: str, uid: int) -> None:
    try:
        with get_db_connection() as conn:
            try:
                conn.execute("SELECT saldo_atual FROM contas LIMIT 1")
            except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError):
                _log.warning('[telegram_bot] Erro silencioso em: conn.execute(SELECT saldo_atual FROM contas LIMIT ')
                try:
                    conn.execute("ALTER TABLE contas ADD COLUMN saldo_atual INTEGER NOT NULL DEFAULT 0")
                    conn.commit()
                except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as _e:
                    _log.warning('[telegram_bot] Erro em conn.commit(): %s', _e)
                    _log.warning('[telegram_bot] Erro silenciado (linha ~302): %s', _e)  # auto-logged
                    pass
                    
            contas = conn.execute("SELECT nome, saldo_atual FROM contas WHERE usuario_id=? ORDER BY nome", (uid,)).fetchall()
            mes_ym_atual = date.today().strftime("%Y-%m")
            _, lanc_expr = _lancamentos_sql_ctx(conn, "telegram:cmd_saldo", alias="l")
            cartoes = conn.execute(
                f"""SELECT c.nome, c.limite,
                          COALESCE((
                              SELECT ABS(SUM(l.valor))
                              FROM lancamentos l
                              WHERE l.meio_pagamento = 'cartao_' || CAST(c.id AS TEXT)
                                AND l.usuario_id = c.usuario_id
                                AND {lanc_expr['ciclo_ref']} = ?
                          ), 0) AS gasto_atual
                   FROM cartoes c WHERE c.usuario_id=?""",
                (mes_ym_atual, uid,)
            ).fetchall()

        linhas = ["🏦 <b>Posição Consolidada (Tesouraria)</b>\n"]
        total = 0.0
        for c in contas:
            s = float(c["saldo_atual"] or 0) / 100
            total += s
            emoji = "🟢" if s >= 0 else "🔴"
            linhas.append(f"{emoji} <b>{c['nome']}</b>: {_brl_r(s)}")

        if cartoes:
            linhas.append("\n💳 <b>Exposição de Crédito (Faturas)</b>")
            for c in cartoes:
                lim = float(c["limite"] or 0) / 100
                gasto = float(c["gasto_atual"] or 0) / 100
                disp = lim - gasto
                pct = (gasto / lim * 100) if lim > 0 else 0
                linhas.append(f"🔲 <b>{c['nome']}</b>: {_brl_r(gasto)} comprometido de {_brl_r(lim)} ({pct:.0f}%)\n   Margem Livre: {_brl_r(disp)}")

        linhas.append(f"\n💰 <b>Liquidez Imediata: {_brl_r(total)}</b>")
        enviar_mensagem(chat_id, "\n".join(linhas))
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, ValueError, TypeError) as e:
        _log.warning('[telegram_bot] Erro em enviar_mensagem(chat_id, n.join(linhas)): %s', e)
        _log.error("[Telegram] cmd_saldo erro: %s", e)
        enviar_mensagem(chat_id, f"❌ Falha ao extrair saldos das instituições bancárias.")


def cmd_resumo(chat_id: str, uid: int, args: str = "") -> None:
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
            top_cats = top_categorias_despesa(conn, uid, contexto='telegram:cmd_resumo', mes_ref=mes_ym, limit=3)
            
            score_row = conn.execute("SELECT score, nivel FROM score_historico WHERE usuario_id=? ORDER BY ano_mes DESC LIMIT 1", (uid,)).fetchone()

        mes_nome = ["Jan","Fev","Mar","Abr","Mai","Jun","Jul","Ago","Set","Out","Nov","Dez"][int(mes_ym[5:7])-1]
        taxa = (kpis["saldo"] / kpis["receitas"] * 100) if kpis["receitas"] > 0 else 0

        linhas = [
            f"📊 <b>Fechamento Executivo — {mes_nome}/{mes_ym[:4]}</b>\n",
            f"📥 Volume de Entradas:  <b>{_brl_r(kpis['receitas'])}</b>",
            f"📤 Volume de Saídas:  <b>{_brl_r(kpis['despesas'])}</b>",
            f"{'📈' if kpis['saldo']>=0 else '📉'} Resultado Líquido:      <b>{_brl_r(kpis['saldo'])}</b>",
            f"💾 Margem de Retenção:  <b>{taxa:.1f}%</b>",
        ]
        
        if top_cats:
            linhas.append("\n📉 <b>Concentração de Saídas (Top 3)</b>")
            for i, c in enumerate(top_cats, 1):
                linhas.append(f"  {i}. {c.get('cat') or 'Não Classificado'}: {_brl(c.get('total_cent'))}")
                
        if score_row:
            linhas.append(f"\n⭐ Health Score: <b>{score_row['score']}/100</b> ({score_row['nivel']})")

        enviar_mensagem(chat_id, "\n".join(linhas))
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, ValueError, TypeError) as e:
        _log.warning('[telegram_bot] Erro em enviar_mensagem(chat_id, n.join(linhas)): %s', e)
        _log.error("[Telegram] cmd_resumo erro: %s", e)
        enviar_mensagem(chat_id, "❌ Falha ao compilar o relatório executivo.")


def cmd_lancar(chat_id: str, uid: int, texto: str) -> None:
    if not texto.strip():
        enviar_mensagem(chat_id, (
            "🤖 <b>Assistente de Registro IA</b>\n\n"
            "Descreva a operação naturalmente:\n"
            "<code>/lancar paguei 45 no posto ipiranga no crédito</code>\n"
            "<code>/lancar recebi 3000 de rendimentos hoje no banco X</code>\n"
            "<code>/lancar 120 energia eletrica vencimento 15</code>"
        ))
        return

    try:
        from lancar_texto import _parse_linguagem_natural

        with get_db_connection() as conn:
            parsed = _parse_linguagem_natural(texto, conn, uid)
            if not parsed.get("valor"):
                enviar_mensagem(chat_id, "⚠️ Falha algorítmica: Não foi possível extrair o montante exato da sua frase. Tente ser mais numérico.")
                return

            valor = parsed["valor"]
            descricao = parsed.get("descricao") or texto[:60]
            data_comp = parsed.get("data") or date.today().isoformat()
            cat_id = parsed.get("id_categoria")
            sub_id = parsed.get("id_subcategoria")
            meio = parsed.get("meio_pagamento") or "dinheiro"
            cat_nome = parsed.get("trilha_categoria") or parsed.get("cat_nome") or "Sem categoria"
            periodicidade = (parsed.get("periodicidade_recorrencia") or "").strip().lower()
            debito_automatico = 1 if parsed.get("debito_automatico") else 0
            tipo = "📥 CRÉDITO" if valor > 0 else "📤 DÉBITO"

            import secrets as _sec
            temp_id = _sec.token_hex(6)
            ai_feedback = None
            if cat_id:
                ai_feedback = {
                    "id_categoria_sugerida": cat_id,
                    "id_subcategoria_sugerida": sub_id,
                    "fonte_sugestao": parsed.get("fonte_categoria") or "telegram",
                    "confianca_sugestao": parsed.get("confianca") or 0.0,
                }
            op_feedback = {
                "meio_pagamento_sugerido": parsed.get("meio_pagamento") or meio,
                "periodicidade_recorrencia": periodicidade,
                "debito_automatico": bool(debito_automatico),
                "possivel_transferencia": bool(parsed.get("possivel_transferencia")),
                "confianca_operacional": parsed.get("confianca_operacional") or 0.0,
                "fonte_operacional": parsed.get("fonte_operacional") or 'telegram',
            }

            dados_json = json.dumps({
                "uid": uid,
                "valor": valor,
                "descricao": descricao,
                "data": data_comp,
                "cat_id": cat_id,
                "sub_id": sub_id,
                "meio": meio,
                "periodicidade": periodicidade,
                "debito_automatico": debito_automatico,
                "ai_feedback": ai_feedback,
                "op_feedback": op_feedback,
            })

            conn.execute(
                "CREATE TABLE IF NOT EXISTS telegram_pendentes (id TEXT PRIMARY KEY, dados TEXT, criado_em TEXT DEFAULT CURRENT_TIMESTAMP)"
            )
            conn.execute("INSERT INTO telegram_pendentes (id, dados) VALUES (?, ?)", (temp_id, dados_json))
            conn.commit()

            teclado = {
                "inline_keyboard": [[
                    {"text": "✅ Confirmar", "callback_data": f"confirm_lancar:{temp_id}"},
                    {"text": "❌ Abortar",  "callback_data": f"cancel_lancar:{temp_id}"},
                ]]
            }

            detalhes_operacionais = []
            meta_categoria = parsed.get("meta_categoria") or {}
            meta_operacional = parsed.get("meta_operacional") or {}
            if periodicidade in {"mensal", "semanal", "anual"}:
                detalhes_operacionais.append(f"🔁 Recorrência: {periodicidade}")
            if debito_automatico:
                detalhes_operacionais.append("🏦 Débito automático sugerido")
            if parsed.get("possivel_transferencia"):
                rota = " → ".join([x for x in [parsed.get("conta_origem_nome"), parsed.get("conta_destino_nome")] if x]) or "movimentação interna"
                detalhes_operacionais.append(f"↔️ Possível transferência: {rota}")
            detalhes_operacionais.extend(construir_linhas_meta_texto(meta_categoria, meta_operacional))

            mensagem = (
                f"📋 <b>Auditoria de Transação. Confirmar?</b>\n\n"
                f"{tipo}: <b>{_brl(abs(valor))}</b>\n"
                f"📝 Especificação: {descricao}\n"
                f"📁 Centro de Custo: {cat_nome}\n"
                f"📅 Data Contábil: {data_comp}\n"
                f"💳 Conta/Origem: {meio.replace('conta_', 'Conta ').replace('cartao_', 'Cartão ')}"
            )
            if detalhes_operacionais:
                mensagem += "\n" + "\n".join(detalhes_operacionais)
            enviar_mensagem(chat_id, mensagem, reply_markup=teclado)

    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, json.JSONDecodeError, ValueError, TypeError) as e:
        _log.warning('[telegram_bot] cmd_lancar falhou: %s', e)
        _log.error("[Telegram] cmd_lancar: %s", e)
        enviar_mensagem(chat_id, "❌ Falha ao processar o motor de linguagem natural.")


def cmd_pendentes(chat_id: str, uid: int) -> None:
    try:
        with get_db_connection() as conn:
            _, lanc_expr = _lancamentos_sql_ctx(conn, "telegram:cmd_pendentes", alias="l")
            rows = conn.execute(
                f"""SELECT l.descricao, l.valor, COALESCE({lanc_expr['vencimento']}, l.data_competencia) AS vencimento, c.nome AS cat
                   FROM lancamentos l LEFT JOIN categorias c ON c.id = l.id_categoria
                   WHERE l.usuario_id=? AND COALESCE({lanc_expr['realizado']},'SIM') = 'NAO'
                   ORDER BY COALESCE({lanc_expr['vencimento']}, l.data_competencia) ASC LIMIT 10""", (uid,)
            ).fetchall()

        if not rows:
            enviar_mensagem(chat_id, "✅ Nenhuma pendência financeira identificada no seu painel.")
            return

        linhas = [f"⏳ <b>Obrigações Pendentes ({len(rows)})</b>\n"]
        for r in rows:
            v = float(r["valor"] or 0) / 100
            venc = r["vencimento"] or "Sem prazo"
            emoji = "🔴" if venc and venc < date.today().isoformat() else "🟡"
            linhas.append(f"{emoji} <b>{r['descricao'][:30]}</b>\n   {_brl_r(abs(v))} · Vencimento: {venc}")
            
        enviar_mensagem(chat_id, "\n".join(linhas))
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, ValueError, TypeError):
        _log.warning('[telegram_bot] Erro silencioso em: enviar_mensagem(chat_id, n.join(linhas))')
        enviar_mensagem(chat_id, "❌ Falha ao processar obrigações a pagar.")


def cmd_metas(chat_id: str, uid: int) -> None:
    try:
        with get_db_connection() as conn:
            metas = conn.execute(
                "SELECT nome, valor_alvo, valor_atual, data_prazo, icone FROM metas WHERE usuario_id=? AND ativa=1 ORDER BY data_prazo ASC LIMIT 8", (uid,)
            ).fetchall()

        if not metas:
            enviar_mensagem(chat_id, "🎯 Nenhum objetivo estratégico configurado em sua base de dados.")
            return

        linhas = ["🎯 <b>Monitoramento de Objetivos</b>\n"]
        for m in metas:
            alvo = float(m["valor_alvo"] or 0) / 100
            atual = float(m["valor_atual"] or 0) / 100
            pct = (atual / alvo * 100) if alvo > 0 else 0
            icone = m["icone"] or "🎯"
            prazo = f" · Prazo: {m['data_prazo']}" if m["data_prazo"] else ""
            linhas.append(f"{icone} <b>{m['nome']}</b>{prazo}\n   {_barra(pct, 8)}\n   Alocado: {_brl_r(atual)} de {_brl_r(alvo)}")
            
        enviar_mensagem(chat_id, "\n".join(linhas))
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, ValueError, TypeError):
        _log.warning('[telegram_bot] Erro silencioso em: enviar_mensagem(chat_id, n.join(linhas))')
        enviar_mensagem(chat_id, "❌ Falha ao sincronizar painel de objetivos.")


def cmd_orcamento(chat_id: str, uid: int) -> None:
    try:
        mes_ym = date.today().strftime("%Y-%m")
        with get_db_connection() as conn:
            orc_rows = conn.execute(
                """SELECT o.id_categoria, o.valor AS valor_limite, c.nome AS cat
                   FROM orcamentos o
                   LEFT JOIN categorias c ON c.id = o.id_categoria
                   WHERE o.usuario_id=? AND o.ano_mes=?""",
                (uid, mes_ym),
            ).fetchall()
            gasto_map = {
                int(r['id_categoria']): int(r['total_cent'] or 0)
                for r in top_categorias_despesa(conn, uid, contexto='telegram:cmd_orcamento:gastos', mes_ref=mes_ym, limit=None)
                if r.get('id_categoria') is not None
            }
            orcamentos = []
            for r in orc_rows:
                cid = int(r['id_categoria']) if r['id_categoria'] not in (None, '') else None
                orcamentos.append({
                    'valor_limite': int(r['valor_limite'] or 0),
                    'valor_atual': int(gasto_map.get(cid, 0)),
                    'cat': r['cat'],
                })
            orcamentos.sort(key=lambda r: int(r.get('valor_atual') or 0), reverse=True)
            orcamentos = orcamentos[:8]
            kpis = _kpis_mes(conn, uid, mes_ym)

        if not orcamentos:
            enviar_mensagem(chat_id, "📊 Nenhum teto orçamentário configurado para este exercício.")
            return

        linhas = [f"🎯 <b>Teto Orçamentário — {mes_ym}</b>\n", f"Burn Rate Global: {_brl_r(kpis['despesas'])}\n"]
        for o in orcamentos:
            lim = float(o["valor_limite"] or 0) / 100
            gasto = float(o["valor_atual"] or 0) / 100
            pct = (gasto / lim * 100) if lim > 0 else 0
            status = "🔴" if pct >= 100 else "🟠" if pct >= 80 else "🟢"
            linhas.append(f"{status} <b>{o['cat'] or 'Global'}</b>\n   {_barra(pct, 8)}\n   Consumo: {_brl_r(gasto)} de {_brl_r(lim)}")

        enviar_mensagem(chat_id, "\n".join(linhas))
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, ValueError, TypeError):
        _log.warning('[telegram_bot] Erro silencioso em: enviar_mensagem(chat_id, n.join(linhas))')
        enviar_mensagem(chat_id, f"❌ Falha ao consolidar parâmetros orçamentários.")

def cmd_alertas(chat_id: str, uid: int) -> None:
    try:
        with get_db_connection() as conn:
            cfg = conn.execute("SELECT * FROM telegram_usuarios WHERE chat_id=? AND ativo=1", (str(chat_id),)).fetchone()
            
        if not cfg:
            enviar_mensagem(chat_id, "❌ Canal não sincronizado.")
            return
            
        s = lambda v: "✅" if v else "❌"
        enviar_mensagem(chat_id, (
            "🔔 <b>Central de Notificações Ativas</b>\n\n"
            f"{s(cfg['notif_vencimentos'])} Monitoramento de Vencimentos\n"
            f"{s(cfg['notif_orcamento'])} Auditoria de Limites Orçamentários\n"
            f"{s(cfg['notif_semanal'])} Dossiê Financeiro Semanal\n"
            f"{s(cfg['notif_lancamento'])} Validação de Lançamentos via Web\n\n"
            "Para modificar suas preferências, acesse <b>Configurações → Integração Telegram</b> na plataforma web."
        ))
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError):
        _log.warning('[telegram_bot] Erro silencioso em: ))')
        enviar_mensagem(chat_id, "❌ Falha ao buscar parâmetros do sistema.")


def cmd_extrato(chat_id: str, uid: int, args: str = "") -> None:
    try:
        n = min(int(args.strip()) if args.strip().isdigit() else 7, 15)
        with get_db_connection() as conn:
            rows = transacoes_recentes(conn, uid, contexto='telegram:cmd_extrato', limite=n)

        if not rows:
            enviar_mensagem(chat_id, "🧾 Nenhum registro encontrado no seu Livro Caixa.")
            return

        linhas = [f"🧾 <b>Extrato Recente ({n} registros)</b>\n"]
        for r in rows:
            emoji = "📤" if int(r.get("valor_cent") or 0) < 0 else "📥"
            linhas.append(f"{emoji} {(r.get('data') or '')[:10]} · {str(r.get('descricao') or '')[:25]} · <b>{_brl(abs(int(r.get('valor_cent') or 0)))}</b>")

        enviar_mensagem(chat_id, "\n".join(linhas))
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, ValueError, TypeError):
        _log.warning('[telegram_bot] Erro silencioso em: enviar_mensagem(chat_id, n.join(linhas))')
        enviar_mensagem(chat_id, "❌ Falha de comunicação com a base de dados.")

def cmd_categorias(chat_id: str, uid: int) -> None:
    try:
        mes_ym = date.today().strftime("%Y-%m")
        with get_db_connection() as conn:
            gastos_map = {
                int(r['id_categoria']): int(r['total_cent'] or 0)
                for r in top_categorias_despesa(conn, uid, contexto='telegram:cmd_categorias:gastos', mes_ref=mes_ym, limit=None)
                if r.get('id_categoria') is not None
            }
            budget_rows = conn.execute(
                "SELECT id_categoria, valor FROM orcamentos WHERE usuario_id=? AND ano_mes=?",
                (uid, mes_ym),
            ).fetchall()
            budget_map = {int(r['id_categoria']): int(r['valor'] or 0) for r in budget_rows if r['id_categoria'] not in (None, '')}
            cats = conn.execute(
                """SELECT id, nome FROM categorias
                   WHERE usuario_id=? AND COALESCE(ativo,1)=1 AND tipo='Despesa'
                   ORDER BY nome""",
                (uid,),
            ).fetchall()
            rows = []
            for c in cats:
                cid = int(c['id'])
                rows.append({
                    'nome': c['nome'],
                    'gasto_cent': int(gastos_map.get(cid, 0)),
                    'orc_cent': int(budget_map.get(cid, 0)),
                })
            rows.sort(key=lambda r: int(r.get('gasto_cent') or 0), reverse=True)
            rows = rows[:12]

        if not rows:
            enviar_mensagem(chat_id, "📂 Tabela de centros de custo vazia para o período.")
            return

        linhas = [f"📂 <b>Análise de Centros de Custo — {mes_ym}</b>\n"]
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
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, ValueError, TypeError):
        _log.warning('[telegram_bot] Erro silencioso em: enviar_mensagem(chat_id, n.join(linhas))')
        enviar_mensagem(chat_id, "❌ Falha ao compilar análise de categorias.")

def _html_para_texto(html: str) -> str:
    import re as _re
    txt = _re.sub(r"<b>(.*?)</b>", r"\1", html, flags=_re.IGNORECASE | _re.DOTALL)
    txt = _re.sub(r"<i>(.*?)</i>", r"\1", txt, flags=_re.IGNORECASE | _re.DOTALL)
    txt = _re.sub(r"<br\s*/?>", "\n", txt, flags=_re.IGNORECASE)
    txt = _re.sub(r"<hr[^>]*>", "\n" + "─" * 20 + "\n", txt, flags=_re.IGNORECASE)
    txt = _re.sub(r"<[^>]+>", "", txt)
    return txt.strip()[:3800]


def _get_cfg_usuario(conn, uid: int) -> dict:
    try:
        from database import _ensure_user_config
        return _ensure_user_config(conn, uid)
    except Exception as _e:  # TODO: narrow exception type
        _log.warning('[telegram_bot] Erro em return _ensure_user_config(conn, uid): %s', _e)
        _log.warning('[telegram_bot] Erro silenciado (linha ~637): %s', _e)  # auto-logged
        return {}


def cmd_ia(chat_id: str, uid: int, pergunta: str) -> None:
    if not pergunta.strip():
        enviar_mensagem(chat_id, (
            "💬 <b>Módulo de Inteligência Artificial</b>\n\n"
            "Modo de uso: <code>/ia &lt;sua consulta&gt;</code>\n\n"
            "Exemplos práticos:\n"
            "• <code>/ia qual foi a evolução do meu patrimônio este mês?</code>\n"
            "• <code>/ia a minha reserva de emergência está adequada?</code>\n"
            "• <code>/ia detalhe as faturas de cartão em aberto</code>\n\n"
            "Ou <b>escreva normalmente</b> para registrar despesas:\n"
            "<code>gastei 80 reais no restaurante com cartão</code>"
        ))
        return
        
    enviar_mensagem(chat_id, "🧠 Processando análise neural do seu banco de dados...")
    try:
        from ai_services import build_ai_snapshot, gerar_resposta_assistente
        from common import _visao_where
        
        with get_db_connection() as conn:
            cfg = _get_cfg_usuario(conn, uid)
            mes = date.today().strftime("%Y-%m")
            _, _, modo_casa, casa_id = _visao_where(conn, uid)
            snapshot = build_ai_snapshot(conn, uid, mes, cfg, casa_id if modo_casa else None)
            resultado = gerar_resposta_assistente(pergunta, snapshot, cfg, conn=conn, uid=uid)
            
        resposta = _html_para_texto(resultado["resposta"])
        enviar_mensagem(chat_id, resposta)
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as e:
        _log.warning('[telegram_bot] Erro em enviar_mensagem(chat_id, resposta): %s', e)
        _log.error("[Telegram] cmd_ia: %s", e)
        enviar_mensagem(chat_id, "❌ Falha no motor preditivo. Confirme se as chaves da API de Inteligência Artificial estão configuradas no servidor.")


def _e_pergunta(texto: str) -> bool:
    """Verifica se um texto livre é uma consulta ao assistente ou um lançamento de despesa."""
    t = texto.lower().strip()
    interrogativas = ("qual", "quanto", "quando", "como", "onde", "por que", "o que", "me mostra", "me diz", "analisa", "simula")
    verbos_consulta = ("mostra", "lista", "ver", "saldo", "resumo", "extrato", "quanto tenho", "como estou", "estourei", "relatorio")
    tem_numero = bool(re.search(r"\d", t))
    
    if t.endswith("?"): return True
    if any(t.startswith(i) for i in interrogativas): return True
    if any(v in t for v in verbos_consulta) and not tem_numero: return True
    
    return False


def _processar_callback(cb: dict) -> None:
    chat_id = str((cb.get("message") or {}).get("chat", {}).get("id", ""))
    data = cb.get("data", "")
    callback_query_id = cb.get("id", "")

    _api("answerCallbackQuery", callback_query_id=callback_query_id)

    if data.startswith("confirm_lancar:"):
        temp_id = data.split(":", 1)[1]
        try:
            from common import _inserir_lancamento
            from services_v21_additions import registrar_feedback_categorizacao, registrar_feedback_operacional
            with get_db_connection() as conn:
                row = conn.execute("SELECT dados FROM telegram_pendentes WHERE id=?", (temp_id,)).fetchone()
                if not row:
                    enviar_mensagem(chat_id, "⚠️ O token de confirmação expirou. Refaça a operação via /lancar.")
                    return
                    
                pendente = json.loads(row["dados"])
                conn.execute("DELETE FROM telegram_pendentes WHERE id=?", (temp_id,))
                
                uid = pendente["uid"]
                lanc_id = _inserir_lancamento(
                    conn, uid, pendente["valor"], pendente["descricao"], None,
                    pendente.get("cat_id"), pendente.get("sub_id"), pendente["meio"], pendente["data"],
                    None, None, "SIM", 0
                )
                periodicidade = str(pendente.get("periodicidade") or "").strip().lower()
                if periodicidade in {"mensal", "semanal", "anual"}:
                    try:
                        dia_venc, dia_semana, mes_vencimento = dia_referencia_para_recorrencia(pendente["data"], periodicidade)
                        criar_recorrencia(conn, uid, descricao=pendente["descricao"], valor_centavos=pendente["valor"], id_categoria=pendente.get("cat_id"), id_subcategoria=pendente.get("sub_id"), meio_pagamento=pendente["meio"], dia_vencimento=dia_venc, frequencia=periodicidade, debito_automatico=1 if pendente.get("debito_automatico") else 0, dia_semana=dia_semana, mes_vencimento=mes_vencimento)
                        conn.execute("UPDATE lancamentos SET recorrente=1, periodicidade=? WHERE id=? AND usuario_id=?", (periodicidade, int(lanc_id), uid))
                    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, ValueError, TypeError) as _e:
                        _log.warning("[telegram_bot] recorrencia confirmar: %s", _e)
                if pendente.get("cat_id"):
                    try:
                        ai_feedback = pendente.get("ai_feedback") if isinstance(pendente.get("ai_feedback"), dict) else None
                        registrar_feedback_categorizacao(
                            conn, uid, pendente["descricao"], pendente.get("meio") or '', pendente.get("cat_id"), pendente.get("sub_id"),
                            id_categoria_sugerida=ai_feedback.get("id_categoria_sugerida") if ai_feedback else None,
                            id_subcategoria_sugerida=ai_feedback.get("id_subcategoria_sugerida") if ai_feedback else None,
                            fonte_sugestao=str((ai_feedback or {}).get("fonte_sugestao") or "telegram"),
                            confianca_sugestao=(ai_feedback or {}).get("confianca_sugestao"),
                            canal="telegram",
                        )
                    except Exception as _e_feedback:  # TODO: narrow exception type
                        _log.warning("[telegram_bot] feedback confirmar: %s", _e_feedback)
                try:
                    registrar_feedback_operacional(
                        conn, uid, pendente["descricao"],
                        meio_aplicado=pendente.get("meio") or '',
                        periodicidade_aplicada=periodicidade,
                        debito_automatico_aplicado=bool(pendente.get("debito_automatico")),
                        transferencia_aplicada=False,
                        sugestao=pendente.get("op_feedback") if isinstance(pendente.get("op_feedback"), dict) else None,
                        canal='telegram',
                    )
                except Exception as _e_feedback_oper:  # TODO: narrow exception type
                    _log.debug('[telegram_bot] feedback operacional confirmar: %s', _e_feedback_oper)
                conn.commit()
                
            tipo = "📥 CRÉDITO" if pendente["valor"] > 0 else "📤 DÉBITO"
            enviar_mensagem(chat_id, (
                f"✅ <b>Transação contabilizada com sucesso!</b>\n\n"
                f"{tipo}: <b>{_brl_r(abs(pendente['valor'])/100)}</b>\n"
                f"📝 {pendente['descricao']}\n"
                f"📅 Ref: {pendente['data']}"
            ))
        except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as e:
            _log.warning('[telegram_bot] Erro em )): %s', e)
            _log.error("[Telegram] confirm_lancar: %s", e)
            enviar_mensagem(chat_id, "❌ Falha ao consolidar transação na base oficial.")

    elif data.startswith("cancel_lancar:"):
        temp_id = data.split(":", 1)[1]
        try:
            with get_db_connection() as conn:
                conn.execute("DELETE FROM telegram_pendentes WHERE id=?", (temp_id,))
                conn.commit()
        except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as _e:
            _log.warning('[telegram_bot] Erro em conn.commit(): %s', _e)
            _log.warning('[telegram_bot] Erro silenciado (linha ~733): %s', _e)  # auto-logged
            pass
        enviar_mensagem(chat_id, "🛑 Operação abortada com sucesso.")


def cmd_ajuda(chat_id: str, uid: Optional[int]) -> None:
    vinculado = "✅ Canal Seguro Estabelecido" if uid else "⚠️ <i>Canal Não Sincronizado — exija o comando /vincular</i>"
    enviar_mensagem(chat_id, (
        f"🏛️ <b>Painel Operacional Bot {APP_VERSION}</b>\n{vinculado}\n\n"
        "<b>🤖 Auditoria Neural (IA)</b>\n"
        "/ia &lt;consulta&gt; — Aciona o motor analítico\n"
        "  Ex: <code>/ia detalhe as saídas desta semana</code>\n\n"
        "<b>💳 Posição e Relatórios</b>\n"
        "/saldo — Status de liquidez em contas\n"
        "/resumo [mes] — DRE e Fechamento Executivo\n"
        "/extrato [n] — Histórico do Livro Caixa\n"
        "/categorias — Análise de Centros de Custo\n"
        "/pendentes — Listagem de Obrigações\n"
        "/metas — Monitoramento de Metas Globais\n"
        "/orcamento — Auditoria de Limites de Gastos\n\n"
        "<b>✍️ Aportes e Entradas</b>\n"
        "/lancar &lt;texto&gt; — Disparar processamento semântico\n"
        "  Ex: <code>/lancar uber 40 reais crédito</code>\n\n"
        "<b>📂 OCR e Extração</b>\n"
        "Envie a foto de um comprovante (JPG/PNG) ou documento PDF/CSV/OFX para extração robótica de dados.\n\n"
        "<b>⚙️ Configurações do App</b>\n"
        "/alertas — Gerenciar permissões de PUSH\n"
        "/vincular &lt;token&gt; — Autorizar este dispositivo"
    ))


# ── Handler de documentos (fatura / extrato) com Inteligência ──────────────

_EXTS_SUPORTADAS = {".csv", ".ofx", ".ofc", ".pdf", ".xlsx", ".xls"}

def _processar_documento(chat_id: str, uid: int, doc: dict) -> None:
    import os, tempfile

    file_name = (doc.get("file_name") or "arquivo").lower()
    mime_type = (doc.get("mime_type") or "").lower()
    file_id = doc.get("file_id", "")

    ext = ""
    for e in _EXTS_SUPORTADAS:
        if file_name.endswith(e):
            ext = e
            break
            
    if not ext:
        if "csv" in mime_type: ext = ".csv"
        elif "ofx" in mime_type or "ofc" in mime_type: ext = ".ofx"
        elif "pdf" in mime_type: ext = ".pdf"
        else:
            enviar_mensagem(chat_id, (
                "⚠️ Formato de arquivo incompatível com o sistema.\n\n"
                "Formatos rigorosamente aceitos: <b>CSV, OFX, OFC, PDF, XLSX</b>\n\n"
                "💡 Para recibos em imagem, envie a foto como documento padrão ou utilize o scanner na versão Web."
            ))
            return

    if not TELEGRAM_BOT_TOKEN:
        enviar_mensagem(chat_id, "❌ Gateway do bot ausente na infraestrutura.")
        return

    try:
        r = _req.get(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getFile", params={"file_id": file_id}, timeout=10)
        result = r.json().get("result", {})
        file_path_tg = result.get("file_path", "")
        
        if not file_path_tg:
            enviar_mensagem(chat_id, "❌ Erro nos pacotes da rede Telegram.")
            return

        file_url = f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{file_path_tg}"
        resp = _req.get(file_url, timeout=30)
        
        if resp.status_code != 200:
            enviar_mensagem(chat_id, f"❌ Conexão abortada pela Cloud (HTTP {resp.status_code}).")
            return

        conteudo = resp.content
        if len(conteudo) / 1024 > 8 * 1024:
            enviar_mensagem(chat_id, "⚠️ Payload rejeitado: Dimensão do arquivo excede o teto de 8 MB.")
            return

        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
            tmp.write(conteudo)
            tmp_path = tmp.name

        try:
            resultado = _importar_arquivo_via_telegram(tmp_path, ext, uid, file_name)
        finally:
            try:
                os.unlink(tmp_path)
            except Exception as _e:  # TODO: narrow exception type
                _log.warning('[telegram_bot] Erro em os.unlink(tmp_path): %s', _e)
                _log.warning('[telegram_bot] Erro silenciado (linha ~827): %s', _e)  # auto-logged
                pass

        if resultado.get("ok"):
            qtd = resultado.get("novos", 0)
            msg = (
                f"✅ <b>Documento recepcionado: {file_name}</b>\n\n"
                f"📊 Registros mapeados: <b>{resultado.get('total', 0)}</b>\n"
                f"✨ Entradas disponibilizadas: <b>{qtd}</b>\n"
                f"🛡️ Duplicidades bloqueadas: <b>{resultado.get('duplicadas', 0)}</b>\n\n"
            )
            if resultado.get("sugestoes_recorrencia"):
                msg += f"🔁 Recorrências sugeridas: <b>{resultado.get('sugestoes_recorrencia', 0)}</b>\n"
            if resultado.get("sugestoes_transferencia"):
                msg += f"↔️ Transferências suspeitas: <b>{resultado.get('sugestoes_transferencia', 0)}</b>\n"
            if qtd > 0:
                msg += "\nPara auditar os registros, acesse <b>Painel Principal → Importar → Inspeção Manual</b>."
            else:
                msg += "ℹ️ Base de dados já atualizada. Nenhum gap matemático."
                
            enviar_mensagem(chat_id, msg)
        else:
            enviar_mensagem(chat_id, f"❌ <b>Bloqueio no Motor de Processamento</b>\n\n{resultado.get('erro', 'Código de falha indeterminado')}")

    except Exception as e:  # TODO: narrow exception type
        _log.warning('[telegram_bot] Erro em enviar_mensagem(chat_id, f❌ <b>Bloqueio no Motor d: %s', e)
        _log.error("[Telegram] Erro a baixar documento: %s", e)
        enviar_mensagem(chat_id, f"❌ Ocorreu um curto-circuito na extração do lote de arquivos.")


def _importar_arquivo_via_telegram(tmp_path: str, ext: str, uid: int, nome_original: str) -> dict:
    import csv
    rows_parsed = []

    try:
        if ext in (".csv", ".xlsx", ".xls"):
            with open(tmp_path, "r", encoding="utf-8-sig", errors="replace") as f:
                sample = f.read(2048)
                f.seek(0)
                dialect = csv.Sniffer().sniff(sample, delimiters=";,\t|")
                reader = csv.DictReader(f, dialect=dialect)
                for row in reader:
                    rows_parsed.append(dict(row))
        elif ext in (".ofx", ".ofc"):
            with open(tmp_path, "r", encoding="latin-1", errors="replace") as f:
                content = f.read()
            rows_parsed = _parse_ofx_simples(content)
        elif ext == ".pdf":
            return {"ok": False, "erro": "O leitor de matrizes PDF via chat será ativado em um patch futuro. Priorize os protocolos CSV/OFX."}
    except (IOError, OSError, FileNotFoundError) as e:
        _log.warning('[telegram_bot] Erro em return {ok: False, erro: O leitor de matrizes PDF : %s', e)
        return {"ok": False, "erro": f"Decodificação abortada: {e}"}

    if not rows_parsed:
        return {"ok": False, "erro": "Documento vazio ou matriz não reconhecida pelas chaves do sistema."}

    total, novos, duplicadas, erros_parse = 0, 0, 0, 0
    sugestoes_recorrencia, sugestoes_transferencia = 0, 0
    import hashlib

    with get_db_connection() as conn:
        try:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS importacoes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    usuario_id INTEGER NOT NULL,
                    nome_arquivo TEXT,
                    criado_em TEXT NOT NULL DEFAULT (datetime('now'))
                )
            """)
        except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as _e:
            _log.warning('[telegram_bot] Erro em ): %s', _e)
            _log.warning('[telegram_bot] Erro silenciado (linha ~890): %s', _e)  # auto-logged
            pass

        conn.execute("INSERT INTO importacoes (usuario_id, nome_arquivo) VALUES (?, ?)", (uid, nome_original))
        importacao_id = conn.execute("SELECT last_insert_rowid() AS id").fetchone()["id"]
        
        # Otimização para uso da IA na importação (Jaccard Match)
        from services_v21_additions import sugerir_categoria_alta_confianca, sugerir_contexto_operacional, construir_linhas_meta_texto

        for row in rows_parsed:
            try:
                data = _mapear_data(row)
                descricao = _mapear_descricao(row)
                valor_str = _mapear_valor(row)
                if not data or not descricao or valor_str is None:
                    erros_parse += 1
                    continue

                try:
                    valor_cent = int(round(float(str(valor_str).replace(".","").replace(",",".")) * 100))
                except (ValueError, TypeError):
                    _log.warning('[telegram_bot] Erro silencioso em: valor_cent = int(round(float(str(valor_str).replac')
                    erros_parse += 1
                    continue

                total += 1
                fp = hashlib.sha256(f"{uid}|{data}|{descricao}|{valor_cent}".encode()).hexdigest()[:32]
                existe = conn.execute("SELECT id FROM extrato_itens WHERE usuario_id=? AND fingerprint=?", (uid, fp)).fetchone()
                
                if existe:
                    duplicadas += 1
                    continue

                # Adivinhação de categoria via IA no momento da leitura do arquivo
                cat_id = None
                sub_id = None
                try:
                    sug = sugerir_categoria_alta_confianca(conn, uid, descricao, abs(valor_cent))
                    if sug and sug.get("id_categoria"):
                        cat_id = sug["id_categoria"]
                        sub_id = sug.get("id_subcategoria")
                except Exception as _e:  # TODO: narrow exception type
                    _log.warning('[telegram_bot] Erro em cat_id = sug[id_categoria]: %s', _e)
                    _log.warning('[telegram_bot] Erro silenciado (linha ~928): %s', _e)  # auto-logged
                    pass

                try:
                    op = sugerir_contexto_operacional(conn, uid, descricao, abs(valor_cent))
                    if op.get("periodicidade_recorrencia"):
                        sugestoes_recorrencia += 1
                    if op.get("possivel_transferencia"):
                        sugestoes_transferencia += 1
                except Exception:  # TODO: narrow exception type
                    pass

                # Se a tabela tiver coluna de categoria, grava
                try:
                    conn.execute(
                        "INSERT INTO extrato_itens (usuario_id, importacao_id, data, descricao, valor, fingerprint, id_categoria, id_subcategoria) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (uid, importacao_id, data, descricao[:200], valor_cent, fp, cat_id, sub_id)
                    )
                except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError):
                    _log.warning('[telegram_bot] Erro silencioso em: )')
                    # Fallback caso seja um banco de dados antigo sem id_categoria no extrato
                    conn.execute(
                        "INSERT INTO extrato_itens (usuario_id, importacao_id, data, descricao, valor, fingerprint) "
                        "VALUES (?,?,?,?,?,?)",
                        (uid, importacao_id, data, descricao[:200], valor_cent, fp)
                    )
                novos += 1

            except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError):
                _log.warning('[telegram_bot] Erro silencioso em: novos += 1')
                erros_parse += 1

        conn.commit()

    return {"ok": True, "total": total, "novos": novos, "duplicadas": duplicadas, "sugestoes_recorrencia": sugestoes_recorrencia, "sugestoes_transferencia": sugestoes_transferencia}


def _mapear_data(row: dict) -> str:
    import re
    for col in ["data", "Data", "DATA", "date", "Date", "Lançamento", "Data lançamento", "DataTransacao", "data_transacao", "Data Compra", "Data Transação"]:
        v = row.get(col, "")
        if v:
            m = re.match(r"(\d{2})/(\d{2})/(\d{4})", str(v).strip())
            if m: return f"{m.group(3)}-{m.group(2)}-{m.group(1)}"
            m = re.match(r"(\d{4})-(\d{2})-(\d{2})", str(v).strip())
            if m: return str(v).strip()[:10]
    return ""


def _mapear_descricao(row: dict) -> str:
    for col in ["descricao", "Descrição", "Descricao", "DESCRICAO", "Histórico", "historico", "Memo", "memo", "Estabelecimento", "Comercio", "Nome do estabelecimento", "description", "Description"]:
        v = row.get(col, "")
        if v: return str(v).strip()[:200]
    for v in row.values():
        s = str(v or "").strip()
        if len(s) > 3 and not s.replace(",","").replace(".","").replace("-","").isdigit():
            return s[:200]
    return ""


def _mapear_valor(row: dict):
    for col in ["valor", "Valor", "VALOR", "amount", "Amount", "Montante", "Crédito", "Débito", "credito", "debito", "Valor (R$)", "Valor Transação", "ValorTransacao"]:
        v = row.get(col, "")
        if v and str(v).strip() not in ("", "-", "0"):
            return str(v).strip().replace("R$", "").replace(" ", "")
    return None


def _parse_ofx_simples(content: str) -> list:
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


# ── Handler de voz/áudio (Etapa 7) ──────────────────────────────────────────

def _baixar_arquivo_telegram(file_id: str) -> Optional[bytes]:
    """Baixa um arquivo do Telegram pelo file_id. Retorna bytes ou None."""
    try:
        r = _req.get(
            f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getFile",
            params={"file_id": file_id}, timeout=10
        )
        file_path_tg = (r.json().get("result") or {}).get("file_path", "")
        if not file_path_tg:
            return None
        url = f"https://api.telegram.org/file/bot{TELEGRAM_BOT_TOKEN}/{file_path_tg}"
        resp = _req.get(url, timeout=30)
        if resp.status_code == 200:
            return resp.content
        _log.warning("[telegram_bot] _baixar_arquivo_telegram status=%s", resp.status_code)
    except (_req.exceptions.RequestException, ConnectionError, TimeoutError, json.JSONDecodeError, ValueError, TypeError) as _e:
        _log.warning("[telegram_bot] _baixar_arquivo_telegram: %s", _e)
    return None


def _transcrever_audio_gemini(audio_bytes: bytes, mime_type: str, api_key: str, model: str) -> Optional[str]:
    """Transcreve áudio via Gemini (suporte nativo a áudio)."""
    import base64
    try:
        audio_b64 = base64.b64encode(audio_bytes).decode()
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        payload = {
            "contents": [{
                "parts": [
                    {"inline_data": {"mime_type": mime_type, "data": audio_b64}},
                    {"text": "Transcreva exatamente o que foi dito neste áudio em português. Retorne apenas o texto transcrito, sem comentários."},
                ]
            }],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 500},
        }
        for tentativa, t_out in enumerate([30, 45], 1):
            try:
                r = _req.post(url, json=payload, timeout=t_out)
                if r.status_code == 200:
                    partes = (((r.json().get("candidates") or [{}])[0].get("content") or {}).get("parts") or [])
                    texto = " ".join(p.get("text", "") for p in partes).strip()
                    return texto or None
                if r.status_code == 429 and tentativa == 1:
                    import time; time.sleep(2); continue
                _log.warning("[telegram_bot] Gemini audio status=%s body=%s", r.status_code, r.text[:200])
                break
            except (_req.exceptions.RequestException, ConnectionError, TimeoutError, json.JSONDecodeError, ValueError, TypeError) as _e:
                _log.warning("[telegram_bot] _transcrever_audio_gemini tentativa=%d: %s", tentativa, _e)
                if tentativa == 1:
                    import time; time.sleep(1); continue
                break
    except (_req.exceptions.RequestException, ConnectionError, TimeoutError, json.JSONDecodeError, ValueError, TypeError) as _e:
        _log.warning("[telegram_bot] _transcrever_audio_gemini: %s", _e)
    return None


def _transcrever_audio_openai(audio_bytes: bytes, filename: str, api_key: str) -> Optional[str]:
    """Transcreve áudio via OpenAI Whisper."""
    try:
        from io import BytesIO
        base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        url = base_url.replace("/chat/completions", "") + "/audio/transcriptions"
        if "chat/completions" not in url:
            url = f"https://api.openai.com/v1/audio/transcriptions"
        r = _req.post(
            url,
            headers={"Authorization": f"Bearer {api_key}"},
            files={"file": (filename, BytesIO(audio_bytes), "audio/ogg")},
            data={"model": "whisper-1", "language": "pt"},
            timeout=40,
        )
        if r.status_code == 200:
            return (r.json().get("text") or "").strip() or None
        _log.warning("[telegram_bot] Whisper status=%s body=%s", r.status_code, r.text[:200])
    except (_req.exceptions.RequestException, ConnectionError, TimeoutError, json.JSONDecodeError, ValueError, TypeError) as _e:
        _log.warning("[telegram_bot] _transcrever_audio_openai: %s", _e)
    return None


def _transcrever_audio(audio_bytes: bytes, cfg: dict, mime_hint: str = "audio/ogg") -> Optional[str]:
    """Orquestra a transcrição: tenta Gemini primeiro, depois Whisper, depois falha graciosamente."""
    from ai_services import _limpar_var
    provider = _limpar_var(cfg.get("ai_provider") or "off").lower()
    model    = _limpar_var(cfg.get("ai_model") or "")
    habil    = bool(int(cfg.get("ai_habilitada", 0)) == 1)

    if not habil or provider in ("off", "local"):
        return None

    # Gemini suporta áudio nativo — tenta primeiro se for o provider configurado
    if provider == "gemini":
        key = _limpar_var(os.getenv("GEMINI_API_KEY", ""))
        m   = model or os.getenv("GEMINI_MODEL") or "gemini-2.5-flash-lite"
        if key:
            resultado = _transcrever_audio_gemini(audio_bytes, mime_hint, key, m)
            if resultado:
                return resultado

    # OpenAI Whisper — funciona independente do provider configurado se a chave existir
    openai_key = _limpar_var(os.getenv("OPENAI_API_KEY", ""))
    if openai_key:
        resultado = _transcrever_audio_openai(audio_bytes, "audio.ogg", openai_key)
        if resultado:
            return resultado

    # Fallback: Gemini mesmo que o provider não seja gemini (pode ter chave configurada)
    if provider != "gemini":
        gemini_key = _limpar_var(os.getenv("GEMINI_API_KEY", ""))
        if gemini_key:
            m = model or os.getenv("GEMINI_MODEL") or "gemini-2.5-flash-lite"
            resultado = _transcrever_audio_gemini(audio_bytes, mime_hint, gemini_key, m)
            if resultado:
                return resultado

    return None


def _processar_voz(chat_id: str, uid: int, msg: dict) -> None:
    """Handler de mensagem de voz ou áudio do Telegram.
    Fluxo: download → transcrição → cmd_lancar (com confirmação).
    Qualquer erro é reportado ao usuário sem afetar outros handlers.
    """
    # Suporta tanto 'voice' (nota de voz OGG) quanto 'audio' (arquivo de áudio)
    voz  = msg.get("voice")
    audio = msg.get("audio")
    obj  = voz or audio

    if not obj:
        return

    file_id   = obj.get("file_id", "")
    duracao   = int(obj.get("duration") or 0)
    mime_type = obj.get("mime_type") or ("audio/ogg" if voz else "audio/mpeg")

    if duracao > 120:
        enviar_mensagem(chat_id, "⚠️ Áudio muito longo. Envie mensagens de voz com até 2 minutos.")
        return

    enviar_mensagem(chat_id, "🎙️ Transcrevendo áudio...")

    try:
        with get_db_connection() as conn:
            from database import _ensure_user_config
            cfg = _ensure_user_config(conn, uid)
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as _e:
        _log.warning("[telegram_bot] _processar_voz cfg: %s", _e)
        cfg = {}

    # Download
    audio_bytes = _baixar_arquivo_telegram(file_id)
    if not audio_bytes:
        enviar_mensagem(chat_id, "❌ Não foi possível baixar o áudio. Tente novamente ou escreva por texto.")
        return

    # Transcrição
    texto_transcrito = _transcrever_audio(audio_bytes, cfg, mime_type)
    if not texto_transcrito:
        enviar_mensagem(chat_id,
            "⚠️ Não foi possível transcrever o áudio.\n\n"
            "Verifique se a IA está configurada em <b>Configurações → Integrações</b> "
            "ou escreva o lançamento em texto: <code>/lancar gasto 50 reais</code>"
        )
        return

    # Passa para o fluxo normal de lançamento — que já exige confirmação
    enviar_mensagem(chat_id, f"📝 <i>Transcrição:</i> <b>{texto_transcrito}</b>\n\nProcessando...")
    cmd_lancar(chat_id, uid, texto_transcrito)


# ── Dispatcher principal ────────────────────────────────────────────────

def processar_update(update: dict) -> None:
    cb = update.get("callback_query")
    if cb:
        try:
            _processar_callback(cb)
        except Exception as e:  # TODO: narrow exception type
            _log.warning('[telegram_bot] Erro em _processar_callback(cb): %s', e)
            _log.error("[Telegram] callback_query error: %s", e)
        return

    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return

    chat_id = str(msg["chat"]["id"])

    if not _verificar_rate_limit(chat_id):
        return

    doc = msg.get("document")
    if doc:
        uid = _get_usuario_id(chat_id)
        if not uid:
            enviar_mensagem(chat_id, "🔒 <b>Acesso Negado:</b> Autentique o seu dispositivo primeiro.\nExecute /start para instruções de liberação.")
            return
        _processar_documento(chat_id, uid, doc)
        return

    # ── Voz / Áudio (Etapa 7) ────────────────────────────────────────────
    if msg.get("voice") or msg.get("audio"):
        uid = _get_usuario_id(chat_id)
        if not uid:
            enviar_mensagem(chat_id, "🔒 <b>Acesso Negado:</b> Autentique o seu dispositivo primeiro.\nExecute /start para instruções de liberação.")
            return
        try:
            _processar_voz(chat_id, uid, msg)
        except Exception as _e:  # TODO: narrow exception type
            _log.error("[telegram_bot] _processar_voz: %s", _e)
            enviar_mensagem(chat_id, "❌ Falha ao processar o áudio. Tente enviar o lançamento por texto.")
        return

    texto_raw = (msg.get("text") or "").strip()
    if not texto_raw:
        return

    uid = _get_usuario_id(chat_id)

    try:
        with get_db_connection() as conn:
            conn.execute("UPDATE telegram_usuarios SET ultimo_comando=?, ultimo_comando_em=datetime('now') WHERE chat_id=?", (texto_raw[:100], chat_id))
            conn.commit()
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as _e:
        _log.warning('[telegram_bot] Erro em conn.commit(): %s', _e)
        _log.warning('[telegram_bot] Erro silenciado (linha ~1044): %s', _e)  # auto-logged
        pass

    if texto_raw.startswith("/"):
        partes = texto_raw.lstrip("/").split(None, 1)
        cmd = partes[0].lower().split("@")[0]
        args = partes[1] if len(partes) > 1 else ""
    else:
        if uid:
            if _e_pergunta(texto_raw):
                cmd, args = "ia", texto_raw
            else:
                cmd, args = "lancar", texto_raw
        else:
            cmd, args = "start", ""

    cmds_publicos = {"start", "vincular", "ajuda", "help"}
    if cmd not in cmds_publicos and not uid:
        enviar_mensagem(chat_id, "🔒 <b>Acesso Negado:</b> Canal não autorizado.\nExecute /start e vincule seu aparelho primário.")
        return

    dispatch = {
        "start":       lambda: cmd_start(chat_id, uid, args),
        "vincular":    lambda: cmd_vincular(chat_id, uid, args),
        "saldo":       lambda: cmd_saldo(chat_id, uid),
        "resumo":      lambda: cmd_resumo(chat_id, uid, args),
        "extrato":     lambda: cmd_extrato(chat_id, uid, args),
        "categorias":  lambda: cmd_categorias(chat_id, uid),
        "ia":          lambda: cmd_ia(chat_id, uid, args),
        "perguntar":   lambda: cmd_ia(chat_id, uid, args),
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
        except Exception as e:  # TODO: narrow exception type
            _log.warning('[telegram_bot] Erro em handler(): %s', e)
            _log.error("[Telegram] Erro no handler %s: %s", cmd, e)
            enviar_mensagem(chat_id, "❌ Sobrecarga do motor interno. Repita o comando.")
    else:
        if uid:
            enviar_mensagem(chat_id, f"❓ Ordem /{cmd} inexistente nos protocolos atuais. Confirme via /ajuda.")


# ── Rotas Flask ───────────────────────────────────────────────────────────────

@bp.route("/telegram/webhook", methods=["POST"])
def webhook():
    secret = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    
    if not TELEGRAM_WEBHOOK_SECRET:
        _log.warning("[Telegram] Webhook recebido mas TELEGRAM_WEBHOOK_SECRET não configurado — rejeitando.")
        return jsonify({"ok": False, "error": "Webhook não autenticado"}), 403
        
    if not hmac.compare_digest(secret or "", TELEGRAM_WEBHOOK_SECRET or ""):  # BUG-004 FIX: timing-safe
        return jsonify({"ok": False}), 403

    try:
        update = request.get_json(force=True, silent=True) or {}
        processar_update(update)
    except Exception as e:  # TODO: narrow exception type
        _log.warning('[telegram_bot] Erro em processar_update(update): %s', e)
        _log.error("[Telegram] Erro no webhook: %s", e)

    return jsonify({"ok": True})


@bp.route("/telegram/registrar-webhook", methods=["POST"])
@login_required
def api_registrar_webhook():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Acesso restrito à classe Administrador."}), 403
    result = registrar_webhook()
    return jsonify(result)


@bp.route("/telegram/registrar-comandos", methods=["POST"])
@login_required
def api_registrar_comandos():
    if not current_user.is_admin:
        return jsonify({"ok": False, "error": "Acesso restrito à classe Administrador."}), 403
    try:
        _registrar_comandos_bot()
        return jsonify({"ok": True, "message": "Comandos indexados nos servidores Cloud."})
    except Exception as e:  # TODO: narrow exception type
        _log.warning('[telegram_bot] Erro em return jsonify({ok: True, message: Comandos indexa: %s', e)
        return jsonify({"ok": False, "error": str(e)}), 500


@bp.route("/telegram/status", methods=["GET", "POST"])
@login_required
def api_status():
    uid = int(current_user.id)
    bot_ok = bool(TELEGRAM_BOT_TOKEN)
    
    with get_db_connection() as conn:
        chats = []
        try:
            # Seguro para o usuário logado
            chats = [dict(r) for r in conn.execute(
                "SELECT chat_id, notif_vencimentos, notif_semanal, notif_lancamento, notif_orcamento FROM telegram_usuarios WHERE usuario_id=? AND ativo=1",
                (uid,)
            ).fetchall()]
        except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as e:
            _log.warning('[telegram_bot] Erro em ).fetchall()]: %s', e)
            _log.error(f"[Telegram Status] Erro ao buscar chats do usuario: {e}")
            
        admin_users = []
        if current_user.is_admin:
            try:
                # ULTRA SEGURO: Apenas extrai as informações básicas sem quebrar o código
                admin_users = [dict(r) for r in conn.execute(
                    """SELECT t.chat_id, u.nome
                       FROM telegram_usuarios t 
                       JOIN usuarios u ON t.usuario_id = u.id 
                       WHERE t.ativo=1"""
                ).fetchall()]
            except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as e:
                _log.warning('[telegram_bot] Erro em ).fetchall()]: %s', e)
                _log.error(f"[Telegram Status] Erro admin_users: {e}")
                
        bot_info = {}
        if bot_ok:
            try: bot_info = _api("getMe").get("result", {})
            except (requests.exceptions.RequestException, ConnectionError, TimeoutError) as _e:
                _log.warning("[telegram_bot] getMe falhou: %s", _e)
                
    return jsonify({"bot_ok": bot_ok, "bot_info": bot_info, "chats": chats, "admin_users": admin_users})


@bp.route("/api/telegram/gerar-codigo", methods=["POST"])
@login_required
def api_gerar_codigo():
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
            conn.execute("UPDATE telegram_codigos SET usado=1 WHERE usuario_id=? AND usado=0", (uid,))
            conn.execute("DELETE FROM telegram_codigos WHERE usado=1 AND criado_em <= datetime('now', '-1 day')")
            conn.execute("INSERT INTO telegram_codigos (usuario_id, codigo) VALUES (?,?)", (uid, codigo))
            conn.commit()

        bot_username = os.getenv("TELEGRAM_BOT_USERNAME", "").strip().lstrip("@")
        deep_link = f"https://t.me/{bot_username}?start={codigo}" if bot_username else None

        return jsonify({"ok": True, "codigo": codigo, "deep_link": deep_link})
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, requests.exceptions.RequestException, ConnectionError, TimeoutError) as e:
        _log.warning('[telegram_bot] Erro em return jsonify({ok: True, codigo: codigo, deep_lin: %s', e)
        return jsonify({"ok": False, "erro": str(e)}), 500


@bp.route("/api/telegram/desvincular", methods=["POST"])
@login_required
def api_desvincular():
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    chat_id = data.get("chat_id")
    
    with get_db_connection() as conn:
        if chat_id:
            conn.execute("UPDATE telegram_usuarios SET ativo=0 WHERE chat_id=? AND usuario_id=?", (str(chat_id), uid))
        else:
            conn.execute("UPDATE telegram_usuarios SET ativo=0 WHERE usuario_id=?", (uid,))
        conn.commit()
        
    return jsonify({"ok": True})


@bp.route("/api/telegram/notificacoes", methods=["POST"])
@login_required
def api_config_notificacoes():
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    chat_id = data.get("chat_id")
    
    if not chat_id:
        return jsonify({"ok": False, "erro": "Variável chat_id corrompida"}), 400
        
    cols = ["notif_vencimentos", "notif_orcamento", "notif_semanal", "notif_lancamento"]
    sets = ", ".join(f"{c}=?" for c in cols)
    vals = [int(bool(data.get(c, 1))) for c in cols]
    
    with get_db_connection() as conn:
        conn.execute(f"UPDATE telegram_usuarios SET {sets} WHERE chat_id=? AND usuario_id=?", vals + [str(chat_id), uid])
        conn.commit()
        
    return jsonify({"ok": True})


# ── Notificações proativas (chamadas pelo scheduler) ─────────────────────────

def notificar_vencimentos_telegram() -> None:
    if not TELEGRAM_BOT_TOKEN:
        return
        
    hoje = date.today().isoformat()
    from datetime import timedelta
    em3 = (date.today() + timedelta(days=3)).isoformat()
    
    try:
        with get_db_connection() as conn:
            links = conn.execute("SELECT usuario_id, chat_id FROM telegram_usuarios WHERE ativo=1 AND notif_vencimentos=1").fetchall()
            for link in links:
                uid, chat_id = link["usuario_id"], link["chat_id"]
                _, lanc_expr = _lancamentos_sql_ctx(conn, "telegram:notificar_vencimentos")
                pend = conn.execute(
                    f"""SELECT descricao, valor, COALESCE({lanc_expr['vencimento']}, data_competencia) AS vencimento FROM lancamentos
                       WHERE usuario_id=? AND COALESCE({lanc_expr['realizado']},'SIM')='NAO' AND COALESCE({lanc_expr['vencimento']}, data_competencia) BETWEEN ? AND ?
                       ORDER BY COALESCE({lanc_expr['vencimento']}, data_competencia) ASC LIMIT 5""", (uid, hoje, em3)
                ).fetchall()
                
                if not pend:
                    continue
                    
                linhas = ["⏰ <b>Aviso de Vencimento Iminente</b>\n"]
                for p in pend:
                    v = abs(float(p["valor"] or 0) / 100)
                    emoji = "🔴" if p["vencimento"] <= hoje else "🟡"
                    linhas.append(f"{emoji} {p['descricao'][:30]} — {_brl_r(v)} · Venc: {p['vencimento']}")
                    
                enviar_mensagem(chat_id, "\n".join(linhas))
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, ValueError, TypeError) as e:
        _log.warning('[telegram_bot] Erro em enviar_mensagem(chat_id, n.join(linhas)): %s', e)
        _log.error("[Telegram] notificar_vencimentos: %s", e)


def notificar_resumo_semanal_telegram() -> None:
    if not TELEGRAM_BOT_TOKEN:
        return
        
    if date.today().weekday() != 0:
        return
        
    from datetime import timedelta
    hoje = date.today()
    fim = (hoje - timedelta(days=1)).isoformat()
    inicio = (hoje - timedelta(days=7)).isoformat()
    
    try:
        with get_db_connection() as conn:
            links = conn.execute("SELECT usuario_id, chat_id FROM telegram_usuarios WHERE ativo=1 AND notif_semanal=1").fetchall()
            for link in links:
                uid, chat_id = link["usuario_id"], link["chat_id"]
                row = resumo_fluxo_intervalo(
                    conn,
                    uid,
                    inicio,
                    fim,
                    contexto='telegram:notificar_resumo_semanal',
                )
                rec = float(row.get('entradas_cent') or 0) / 100.0
                desp = float(row.get('saidas_cent') or 0) / 100.0

                if rec == 0 and desp == 0:
                    continue
                    
                saldo = rec - desp
                enviar_mensagem(chat_id, (
                    f"📅 <b>Balanço Semanal</b> ({inicio} → {fim})\n\n"
                    f"📥 Volume de Entradas:  {_brl_r(rec)}\n"
                    f"📤 Volume de Saídas:  {_brl_r(desp)}\n"
                    f"{'📈' if saldo>=0 else '📉'} Resultado Líquido:     {_brl_r(saldo)}\n\n"
                    "Envie /resumo para o Dossiê Mensal."
                ))
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError, ValueError, TypeError) as e:
        _log.warning('[telegram_bot] Erro em )): %s', e)
        _log.error("[Telegram] notificar_resumo_semanal: %s", e)


def notificar_orcamento_telegram(usuario_id: int, categoria: str, pct: float) -> None:
    if not TELEGRAM_BOT_TOKEN:
        return
        
    try:
        with get_db_connection() as conn:
            chats = conn.execute("SELECT chat_id FROM telegram_usuarios WHERE usuario_id=? AND ativo=1 AND notif_orcamento=1", (usuario_id,)).fetchall()
            
        for c in chats:
            enviar_mensagem(c["chat_id"], (
                f"⚠️ <b>Aviso de Pressão Orçamentária</b>\n\n"
                f"O Centro de Custo <b>{categoria}</b> acaba de comprometer <b>{pct:.0f}%</b> do limite teto parametrizado para o mês.\n"
                "Para visualizar o status analítico, execute /orcamento."
            ))
    except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError) as e:
        _log.warning('[telegram_bot] Erro em )): %s', e)
        _log.error("[Telegram] notificar_orcamento: %s", e)


@bp.route("/telegram/configurar")
@bp.route("/telegram/config")
@login_required
def pagina_configurar():
    is_admin = bool(current_user.is_admin)
    from flask import render_template
    return render_template("telegram_config.html", is_admin=is_admin, app_version=APP_VERSION)