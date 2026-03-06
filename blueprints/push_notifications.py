"""Blueprint de Push Notifications via Web Push API (VAPID).
Fase 3 — UX e Retenção: notificações push nativas no PWA.

Dependências opcionais:
    pip install pywebpush

Se pywebpush não estiver instalado, o endpoint ainda funciona mas não
envia notificações reais (modo graceful degradation).
"""
from __future__ import annotations

import json
import logging
from datetime import date, timedelta

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from database import get_db_connection

bp = Blueprint("push", __name__)
log = logging.getLogger(__name__)

# ── Verifica se pywebpush está disponível ────────────────────────────────────
try:
    from pywebpush import webpush, WebPushException
    _WEBPUSH_AVAILABLE = True
except ImportError:
    _WEBPUSH_AVAILABLE = False
    log.warning("[Push] pywebpush não instalado. Instale com: pip install pywebpush")


def _get_vapid_keys():
    """Recupera as chaves VAPID das settings."""
    try:
        from settings import VAPID_PRIVATE_KEY, VAPID_PUBLIC_KEY, VAPID_CLAIMS_EMAIL
        return VAPID_PRIVATE_KEY, VAPID_PUBLIC_KEY, VAPID_CLAIMS_EMAIL
    except ImportError:
        return "", "", "admin@financaspro.app"


def _send_push(subscription_info: dict, payload: dict) -> bool:
    """Envia notificação push para uma subscrição."""
    if not _WEBPUSH_AVAILABLE:
        return False
    priv_key, pub_key, email = _get_vapid_keys()
    if not priv_key or not pub_key:
        log.warning("[Push] VAPID keys não configuradas.")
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
        log.error(f"[Push] Erro ao enviar: {e}")
        return False
    except Exception as e:
        log.error(f"[Push] Erro inesperado: {e}")
        return False


# ── Rota: retorna VAPID public key ───────────────────────────────────────────
@bp.route("/api/push/vapid-key", methods=["GET"])
def vapid_key():
    _, pub_key, _ = _get_vapid_keys()
    return jsonify({"publicKey": pub_key or ""})


# ── Rota: salva subscrição do usuário ────────────────────────────────────────
@bp.route("/api/push/subscribe", methods=["POST"])
@login_required
def subscribe():
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    subscription = data.get("subscription")
    if not subscription:
        return jsonify({"ok": False, "error": "subscription obrigatório"}), 400

    sub_json = json.dumps(subscription)
    with get_db_connection() as conn:
        # FIX N02: tabela é criada em database.iniciar_banco_automatico().
        # Mantemos o CREATE TABLE IF NOT EXISTS como fallback para bases antigas.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS push_subscriptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                usuario_id INTEGER NOT NULL,
                subscription TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                UNIQUE(usuario_id, subscription),
                FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
            )
        """)
        conn.execute(
            "INSERT OR IGNORE INTO push_subscriptions (usuario_id, subscription) VALUES (?, ?)",
            (uid, sub_json)
        )
        conn.commit()
    return jsonify({"ok": True})


# ── Rota: remove subscrição ──────────────────────────────────────────────────
@bp.route("/api/push/unsubscribe", methods=["POST"])
@login_required
def unsubscribe():
    uid = int(current_user.id)
    data = request.get_json(silent=True) or {}
    endpoint = data.get("endpoint")
    with get_db_connection() as conn:
        if endpoint:
            conn.execute(
                "DELETE FROM push_subscriptions WHERE usuario_id = ? AND subscription LIKE ?",
                (uid, f'%{endpoint}%')
            )
        else:
            conn.execute("DELETE FROM push_subscriptions WHERE usuario_id = ?", (uid,))
        conn.commit()
    return jsonify({"ok": True})


# ── Rota: dispara notificação de teste ───────────────────────────────────────
@bp.route("/api/push/test", methods=["POST"])
@login_required
def test_push():
    uid = int(current_user.id)
    enviados = _disparar_push_usuario(uid, {
        "title": "🔔 Finanças Pro",
        "body": "Notificações push funcionando corretamente!",
        "icon": "/static/icons/icon-192.png",
        "url": "/dashboard",
    })
    return jsonify({"ok": True, "enviados": enviados})


# ── Helper: dispara push para todos os dispositivos de um usuário ─────────
def _disparar_push_usuario(uid: int, payload: dict) -> int:
    """Envia notificação para todos os dispositivos do usuário.
    Retorna o número de envios bem-sucedidos.
    """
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
                "SELECT id, subscription FROM push_subscriptions WHERE usuario_id = ?",
                (uid,)
            ).fetchall()

            for row in subs:
                try:
                    sub_info = json.loads(row["subscription"])
                    ok = _send_push(sub_info, payload)
                    if ok:
                        enviados += 1
                except Exception:
                    pass
    except Exception as e:
        log.error(f"[Push] Erro ao buscar subscrições: {e}")

    return enviados


# ── Job: verificar vencimentos e enviar lembretes ───────────────────────────
def job_lembretes_vencimentos():
    """Deve ser chamado pelo APScheduler diariamente às 08:00.
    Verifica vencimentos nos próximos 2 dias e envia push notifications.
    """
    if not _WEBPUSH_AVAILABLE:
        return

    hoje = date.today()
    limite = (hoje + timedelta(days=2)).strftime("%Y-%m-%d")
    hoje_str = hoje.strftime("%Y-%m-%d")

    try:
        with get_db_connection() as conn:
            rows = conn.execute(
                """SELECT DISTINCT l.usuario_id, l.descricao,
                          COALESCE(l.vencimento, l.data_competencia) AS venc
                   FROM lancamentos l
                   WHERE COALESCE(l.realizado,'SIM') = 'NAO'
                     AND date(COALESCE(l.vencimento, l.data_competencia))
                         BETWEEN date(?) AND date(?)
                   ORDER BY l.usuario_id, venc""",
                (hoje_str, limite)
            ).fetchall()

        por_usuario: dict = {}
        for r in rows:
            uid = r["usuario_id"]
            por_usuario.setdefault(uid, []).append(
                f"{r['descricao']} ({r['venc']})"
            )

        for uid, items in por_usuario.items():
            body = (f"Você tem {len(items)} lançamento(s) vencendo em breve: "
                    f"{', '.join(items[:3])}")
            if len(items) > 3:
                body += f" e mais {len(items) - 3}..."
            _disparar_push_usuario(uid, {
                "title": "⚠️ Vencimentos Próximos",
                "body": body,
                "icon": "/static/icons/icon-192.png",
                "url": "/lancamentos",
            })
    except Exception as e:
        log.error(f"[Push] Erro no job_lembretes_vencimentos: {e}")
