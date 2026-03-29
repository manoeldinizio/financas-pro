"""Blueprint de Push Notifications via Web Push API (VAPID).
Fase 3 — UX e Retenção: notificações push nativas no PWA.
"""
from __future__ import annotations


import json
import logging
from datetime import date, timedelta
import sqlite3

_log = logging.getLogger(__name__)

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from database import get_db_connection

bp = Blueprint("push", __name__)

# ── Verifica se pywebpush está disponível ────────────────────────────────────
try:
    from pywebpush import webpush, WebPushException
    _WEBPUSH_AVAILABLE = True
except ImportError:
    _log.warning('[push_notifications] Erro silencioso em: _WEBPUSH_AVAILABLE = True')
    _WEBPUSH_AVAILABLE = False
    _log.warning("[Push] pywebpush não instalado. Instale com: pip install pywebpush")


def _get_vapid_keys():
    """Recupera as chaves VAPID das settings."""
    try:
        from settings import VAPID_PRIVATE_KEY, VAPID_PUBLIC_KEY, VAPID_CLAIMS_EMAIL
        return VAPID_PRIVATE_KEY, VAPID_PUBLIC_KEY, VAPID_CLAIMS_EMAIL
    except ImportError:
        _log.warning('[push_notifications] Erro silencioso em: return VAPID_PRIVATE_KEY, VAPID_PUBLIC_KEY, VAPID_')
        return "", "", "admin@financaspro.app"


def _send_push(subscription_info: dict, payload: dict) -> bool:
    """Envia notificação push para uma subscrição."""
    if not _WEBPUSH_AVAILABLE:
        return False
    priv_key, pub_key, email = _get_vapid_keys()
    if not priv_key or not pub_key:
        _log.warning("[Push] VAPID keys não configuradas.")
        return False
    try:
        webpush(
            subscription_info=subscription_info,
            data=json.dumps(payload),
            vapid_private_key=priv_key,
            vapid_claims={"sub": f"mailto:{email}"},
        )
        return True
    except WebPushException as e:
        _log.warning('[push_notifications] Erro em return True: %s', e)
        _log.error(f"[Push] Erro ao enviar: {e}")
        return False
    except Exception as e:
        _log.warning('[push_notifications] Erro em return False: %s', e)
        _log.error(f"[Push] Erro inesperado: {e}")
        return False


@bp.route("/api/push/vapid-key", methods=["GET"])
@login_required
def vapid_key():
    _, pub_key, _ = _get_vapid_keys()
    return jsonify({"publicKey": pub_key or ""})


@bp.route("/api/push/subscribe", methods=["POST"])
@login_required
def subscribe():
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    subscription = data.get("subscription")
    if not subscription or not isinstance(subscription, dict):
        return jsonify({"ok": False, "error": "subscription obrigatório"}), 400

    endpoint = subscription.get("endpoint", "")
    sub_json = json.dumps(subscription)
    
    with get_db_connection() as conn:
        # BUGFIX: Criação de tabela mais segura e adição de coluna 'endpoint' real 
        # para evitar o problema de deduplicação de JSON do UNIQUE.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS push_subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                subscription TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        
        # Migração silenciosa caso o banco já exista mas não tenha a coluna endpoint
        try:
            conn.execute("ALTER TABLE push_subscriptions ADD COLUMN endpoint TEXT")
        except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError):
            pass  # coluna já existe — esperado

        try:
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_push_endpoint ON push_subscriptions(usuario_id, endpoint)")
        except (sqlite3.OperationalError, sqlite3.IntegrityError, sqlite3.DatabaseError):
            pass  # índice já existe — esperado

        # Apaga registros antigos daquele mesmo dispositivo antes de salvar o novo
        conn.execute("DELETE FROM push_subscriptions WHERE usuario_id = ? AND (endpoint = ? OR subscription LIKE ?)", 
                     (uid, endpoint, f"%{endpoint}%"))
                     
        conn.execute(
            "INSERT INTO push_subscriptions (usuario_id, endpoint, subscription) VALUES (?, ?, ?)",
            (uid, endpoint, sub_json)
        )
        conn.commit()
    return jsonify({"ok": True})


@bp.route("/api/push/unsubscribe", methods=["POST"])
@login_required
def unsubscribe():
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    endpoint = data.get("endpoint")
    with get_db_connection() as conn:
        if endpoint:
            # Tenta apagar pela nova coluna primeiro, fallback para o LIKE no JSON antigo
            conn.execute(
                "DELETE FROM push_subscriptions WHERE usuario_id = ? AND (endpoint = ? OR subscription LIKE ?)",
                (uid, endpoint, f'%{endpoint}%')
            )
        else:
            conn.execute("DELETE FROM push_subscriptions WHERE usuario_id = ?", (uid,))
        conn.commit()
    return jsonify({"ok": True})


@bp.route("/api/push/test", methods=["POST"])
@login_required
def test_push():
    if not _WEBPUSH_AVAILABLE:
        return jsonify({"ok": False, "error": "A biblioteca pywebpush não está instalada no servidor."})
        
    uid = int(current_user.id)
    enviados = _disparar_push_usuario(uid, {
        "title": "🔔 Finanças Pro",
        "body": "Suas notificações estão configuradas e funcionando!",
        "icon": "/static/icons/icon-192.png",
        "url": "/dashboard",
    })
    
    if enviados == 0:
        return jsonify({"ok": False, "error": "Nenhum dispositivo registrado encontrado para este usuário."})
        
    return jsonify({"ok": True, "enviados": enviados})


def _disparar_push_usuario(uid: int, payload: dict) -> int:
    """Envia notificação para todos os dispositivos do usuário."""
    if not _WEBPUSH_AVAILABLE:
        return 0

    enviados = 0
    try:
        with get_db_connection() as conn:
            exists = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='push_subscriptions'"
            ).fetchone()
            if not exists:
                return 0

            subs = conn.execute(
                "SELECT subscription FROM push_subscriptions WHERE usuario_id = ?",
                (uid,)
            ).fetchall()

            for row in subs:
                try:
                    sub_info = json.loads(row["subscription"])
                    if _send_push(sub_info, payload):
                        enviados += 1
                except Exception as _e:
                    _log.warning('[push_notifications] Erro em enviados += 1: %s', _e)
                    _log.warning('[push_notifications] Erro silenciado (linha ~173): %s', _e)  # auto-logged
                    continue
    except Exception as e:
        _log.warning('[push_notifications] Erro em continue: %s', e)
        _log.error(f"[Push] Erro ao buscar subscrições: {e}")

    return enviados


# ── Job: verificar vencimentos e enviar lembretes ───────────────────────────
def job_lembretes_vencimentos():
    """Deve ser chamado pelo APScheduler diariamente (ex: às 08:00)."""
    if not _WEBPUSH_AVAILABLE:
        return

    hoje = date.today()
    limite = (hoje + timedelta(days=2)).strftime("%Y-%m-%d")
    hoje_str = hoje.strftime("%Y-%m-%d")

    try:
        with get_db_connection() as conn:
            # BUGFIX: Data formatada direto no banco para aparecer bonita na notificação (ex: 07/03)
            rows = conn.execute(
                """SELECT DISTINCT l.usuario_id, l.descricao,
                          strftime('%d/%m', COALESCE(l.vencimento, l.data_competencia)) AS venc_formatado
                   FROM lancamentos l
                   WHERE COALESCE(l.realizado,'SIM') = 'NAO'
                     AND date(COALESCE(l.vencimento, l.data_competencia))
                         BETWEEN date(?) AND date(?)
                   ORDER BY l.usuario_id, COALESCE(l.vencimento, l.data_competencia)""",
                (hoje_str, limite)
            ).fetchall()

        por_usuario: dict = {}
        for r in rows:
            uid = r["usuario_id"]
            por_usuario.setdefault(uid, []).append(
                f"{r['descricao']} ({r['venc_formatado']})"
            )

        for uid, items in por_usuario.items():
            body = (f"Você tem {len(items)} vencimento(s) em breve: "
                    f"{', '.join(items[:3])}")
            if len(items) > 3:
                body += f" e mais {len(items) - 3}..."
                
            _disparar_push_usuario(uid, {
                "title": "⚠️ Atenção aos Vencimentos",
                "body": body,
                "icon": "/static/icons/icon-192.png",
                "url": "/lancamentos?pendentes_vencidos=1",
            })
    except Exception as e:
        _log.warning('[push_notifications] Erro em }): %s', e)
        _log.error(f"[Push] Erro no job_lembretes_vencimentos: {e}")


# 🚀 NOVIDADE: Alerta Proativo de Orçamento Estourado
def alerta_push_orcamento(usuario_id: int, categoria_nome: str, pct_uso: float):
    """
    Função para ser chamada por outros arquivos (ex: services.py) quando um lançamento 
    fizer o usuário ultrapassar a meta de gastos de uma categoria específica.
    """
    if not _WEBPUSH_AVAILABLE or pct_uso < 80:
        return
        
    _disparar_push_usuario(usuario_id, {
        "title": "📉 Alerta de Orçamento",
        "body": f"Cuidado! Você já atingiu {pct_uso:.1f}% do seu orçamento planejado para '{categoria_nome}'.",
        "icon": "/static/icons/icon-192.png",
        "url": "/orcamento",
    })