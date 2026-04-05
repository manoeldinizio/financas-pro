"""Módulo de backup automático e agendamento (Fase 4 — Engenharia e Escalabilidade).

Usa APScheduler para:
  1. Backup diário do banco SQLite → .gz local
  2. Envio opcional para Google Drive (se credenciais configuradas)
  3. Disparo de lembretes push de vencimentos
  4. Manutenção de performance do banco de dados (VACUUM)

Ativação em app.py:
    from blueprints.backup_scheduler import init_scheduler
    init_scheduler(app)
"""
from __future__ import annotations


import gzip
import logging
import os
import shutil
import sqlite3
import tempfile
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Optional

_log = logging.getLogger(__name__)


def _resolve_backup_dir() -> str:
    """Escolhe um diretório de backup gravável, co-localizado com o banco de dados."""
    import tempfile as _tmp
    from pathlib import Path as _Path
    try:
        from database import DB_PATH as _DB_PATH
        _data_dir = str(_Path(_DB_PATH).parent)
    except (ValueError, TypeError):
        _log.warning('[backup_scheduler] Erro silencioso em: _data_dir = str(_Path(_DB_PATH).parent)')
        _data_dir = None
    candidates = [_data_dir, "/var/data/backups", "/data/backups"]
    for d in candidates:
        if not d:
            continue
        _bdir = d if d.endswith("backups") else os.path.join(d, "backups")
        try:
            _Path(_bdir).mkdir(parents=True, exist_ok=True)
            _test = _Path(_bdir) / ".write_test"
            _test.write_text("ok", encoding="utf-8")
            try: _test.unlink()
            except Exception as _te: _log.debug("[backup] Falha ao remover .write_test em %s: %s", _bdir, _te)
            return _bdir
        except (ValueError, TypeError):
            _log.warning('[backup_scheduler] Erro silencioso em: return _bdir')
            continue
    return os.path.join(_tmp.gettempdir(), "financas_backups")


BACKUP_DIR = os.environ.get("BACKUP_DIR") or _resolve_backup_dir()
BACKUP_KEEP_DAYS = int(os.environ.get("BACKUP_KEEP_DAYS", "30"))


def _shutdown_scheduler_quietly(scheduler) -> None:
    """Encerra o scheduler sem propagar erro quando ele já não estiver ativo."""
    try:
        if scheduler and getattr(scheduler, "running", False):
            scheduler.shutdown(wait=False)
    except Exception as exc:
        _log.debug("[Scheduler] Shutdown silencioso ignorado: %s", exc)


def _criar_backup_local() -> Optional[str]:
    """Cria snapshot consistente do SQLite e compacta em .gz (evita backup corrompido)."""
    try:
        from database import DB_PATH
        if not os.path.exists(DB_PATH):
            _log.warning("[Backup] DB_PATH nao encontrado: %s", DB_PATH)
            return None

        Path(BACKUP_DIR).mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = os.path.join(BACKUP_DIR, f"controle_financeiro_{ts}.db.gz")

        # 1) snapshot consistente via sqlite3.Connection.backup()
        tmp_fd, tmp_path = tempfile.mkstemp(
            prefix=f"controle_financeiro_{ts}_", suffix=".db", dir=BACKUP_DIR
        )
        os.close(tmp_fd)
        try:
            with closing(sqlite3.connect(DB_PATH, timeout=30)) as src, closing(sqlite3.connect(tmp_path)) as dst:
                with src, dst:
                    src.backup(dst)
                    try:
                        dst.execute("PRAGMA wal_checkpoint(FULL);")
                    except Exception as _we:
                        _log.warning('[backup_scheduler] Erro em dst.execute(PRAGMA wal_checkpoint(FULL);): %s', _we)
                        _log.debug("[Backup] WAL checkpoint falhou (não crítico): %s", _we)

            # 2) compacta o snapshot
            with open(tmp_path, "rb") as f_in, gzip.open(dest, "wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
        finally:
            try:
                os.remove(tmp_path)
            except Exception as _re:
                _log.warning('[backup_scheduler] Erro em os.remove(tmp_path): %s', _re)
                _log.debug("[Backup] Falha ao remover tmp %s: %s", tmp_path, _re)

        _log.info("[Backup] Backup criado: %s (%.1f KB)", dest, os.path.getsize(dest) / 1024)
        return dest

    except (IOError, OSError, FileNotFoundError):
        _log.warning('[backup_scheduler] Erro silencioso em: return dest')
        _log.exception("[Backup] Erro ao criar backup local")
        return None


def _limpar_backups_antigos():
    """Remove backups locais com mais de BACKUP_KEEP_DAYS dias."""
    try:
        agora = datetime.now().timestamp()
        limite = BACKUP_KEEP_DAYS * 86400
        for f in Path(BACKUP_DIR).glob("controle_financeiro_*.db.gz"):
            if agora - f.stat().st_mtime > limite:
                f.unlink()
                _log.info("[Backup] Arquivo antigo removido: %s", f.name)
    except Exception as e:
        _log.warning('[backup_scheduler] Erro em _log.info([Backup] Arquivo antigo removido: %s, f.n: %s', e)
        _log.warning("[Backup] Erro ao limpar backups: %s", e)


def _enviar_gdrive(caminho_arquivo: str) -> bool:
    """Envia arquivo para Google Drive (requer google-api-python-client)."""
    try:
        from settings import BACKUP_GDRIVE_CREDENTIALS, BACKUP_GDRIVE_FOLDER_ID
    except ImportError:
        _log.warning('[backup_scheduler] Erro silencioso em: from settings import BACKUP_GDRIVE_CREDENTIALS, BA')
        return False

    if not BACKUP_GDRIVE_CREDENTIALS or not BACKUP_GDRIVE_FOLDER_ID:
        return False

    try:
        import json
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaFileUpload
        from google.oauth2.service_account import Credentials

        creds_data = json.loads(BACKUP_GDRIVE_CREDENTIALS)
        creds = Credentials.from_service_account_info(
            creds_data,
            scopes=["https://www.googleapis.com/auth/drive.file"]
        )
        service = build("drive", "v3", credentials=creds, cache_discovery=False)
        file_name = os.path.basename(caminho_arquivo)
        media = MediaFileUpload(caminho_arquivo, mimetype="application/gzip")
        service.files().create(
            body={"name": file_name, "parents": [BACKUP_GDRIVE_FOLDER_ID]},
            media_body=media,
            fields="id",
        ).execute()
        _log.info("[Backup] Enviado para Google Drive: %s", file_name)
        return True
    except ImportError:
        _log.warning('[backup_scheduler] Erro silencioso em: return True')
        _log.warning("[Backup] google-api-python-client nao instalado. Ignorando GDrive.")
        return False
    except Exception as e:
        _log.warning('[backup_scheduler] Erro em return False: %s', e)
        _log.error("[Backup] Erro ao enviar para Google Drive: %s", e)
        return False


def job_backup_diario():
    """Job principal de backup — chamado pelo APScheduler."""
    _log.info("[Backup] Iniciando backup diario...")
    arquivo = _criar_backup_local()
    if arquivo:
        _enviar_gdrive(arquivo)
    _limpar_backups_antigos()
    _log.info("[Backup] Concluido.")


# NOVIDADE: Auto-Manutenção do SQLite (Evita lentidão ao longo dos anos)
def job_manutencao_banco():
    """Executa VACUUM e ANALYZE para desfragmentar e otimizar o banco de dados."""
    try:
        from database import DB_PATH
        if not os.path.exists(DB_PATH):
            return
        _log.info("[Database] Iniciando manutencao semanal (VACUUM e ANALYZE)...")
        with closing(sqlite3.connect(DB_PATH, timeout=60)) as conn:
            with conn:
                conn.execute("VACUUM;")
                conn.execute("ANALYZE;")
        _log.info("[Database] Manutencao concluida com sucesso.")
    except Exception as e:
        _log.warning('[backup_scheduler] Erro em _log.info([Database] Manutencao concluida com suces: %s', e)
        _log.error("[Database] Erro na manutencao do banco: %s", e)


def init_scheduler(app):
    """Inicializa APScheduler com os jobs agendados."""
    existing = getattr(app, "extensions", {}).get("fp_scheduler") if hasattr(app, "extensions") else None
    if existing and getattr(existing, "running", False):
        return existing

    try:
        from apscheduler.schedulers.background import BackgroundScheduler
        from apscheduler.triggers.cron import CronTrigger
    except ImportError:
        _log.warning('[backup_scheduler] Erro silencioso em: from apscheduler.triggers.cron import CronTrigger')
        _log.warning(
            "[Scheduler] APScheduler nao instalado. "
            "Instale com: pip install apscheduler"
        )
        return None

    scheduler = BackgroundScheduler(timezone="America/Sao_Paulo")

    # Backup diário
    scheduler.add_job(
        func=job_backup_diario,
        trigger=CronTrigger(hour=3, minute=0),
        id="backup_diario",
        name="Backup diario do banco",
        replace_existing=True,
        misfire_grace_time=3600,
    )

    # Manutenção semanal do banco de dados (Domingo às 4:00)
    scheduler.add_job(
        func=job_manutencao_banco,
        trigger="cron",
        day_of_week="sun",
        hour=4,
        minute=0,
        id="manutencao_banco",
        replace_existing=True,
    )

    def _job_lembretes():
        try:
            from push_notifications import job_lembretes_vencimentos
            job_lembretes_vencimentos()
        except Exception as e:
            _log.warning('[backup_scheduler] Erro em job_lembretes_vencimentos(): %s', e)
            _log.error("[Scheduler] Erro no job de lembretes: %s", e)

    # Vencimentos (Push Diário)
    scheduler.add_job(
        func=_job_lembretes,
        trigger=CronTrigger(hour=8, minute=0),
        id="lembretes_vencimentos",
        name="Lembretes de vencimentos",
        replace_existing=True,
        misfire_grace_time=3600,
    )

    # Resumo semanal (Push toda segunda às 8h)
    scheduler.add_job(
        func=job_resumo_semanal,
        trigger="cron",
        day_of_week="mon",
        hour=8,
        minute=0,
        id="resumo_semanal",
        replace_existing=True,
    )

    # Aporte automático em metas (todo dia 1 do mês às 6h)
    scheduler.add_job(
        func=job_aporte_automatico_metas,
        trigger="cron",
        day=1,
        hour=6,
        minute=0,
        id="aporte_automatico_metas",
        replace_existing=True,
    )

    # Telegram — vencimentos diários às 8h05
    scheduler.add_job(
        func=job_telegram_vencimentos,
        trigger="cron", hour=8, minute=5,
        id="telegram_vencimentos", replace_existing=True,
    )

    # Telegram — resumo semanal (segunda 8h10)
    scheduler.add_job(
        func=job_telegram_resumo_semanal,
        trigger="cron", day_of_week="mon", hour=8, minute=10,
        id="telegram_resumo_semanal", replace_existing=True,
    )

    scheduler.start()
    if hasattr(app, "extensions"):
        app.extensions["fp_scheduler"] = scheduler
    _log.info("[Scheduler] Iniciado com %d job(s).", len(scheduler.get_jobs()))

    import atexit
    atexit.register(lambda: _shutdown_scheduler_quietly(scheduler))

    return scheduler


# ── v26: Job de resumo semanal via push ───────────────────────────────────

def job_resumo_semanal():
    """Envia push notification com resumo financeiro da semana passada."""
    from datetime import date, timedelta
    from database import get_db_connection, DB_PATH
    import os
    if not os.path.exists(DB_PATH):
        return
    semana_fim   = date.today() - timedelta(days=1)
    semana_inicio = semana_fim - timedelta(days=6)
    try:
        with get_db_connection() as conn:
            usuarios = conn.execute(
                "SELECT id, nome FROM usuarios"
            ).fetchall()
            for u in usuarios:
                uid = u["id"]
                row = conn.execute(
                    """SELECT
                        COALESCE(SUM(CASE WHEN valor > 0 THEN valor ELSE 0 END),0)/100.0 AS rec,
                        COALESCE(SUM(CASE WHEN valor < 0 THEN ABS(valor) ELSE 0 END),0)/100.0 AS desp
                       FROM lancamentos
                       WHERE usuario_id=?
                         AND data_competencia BETWEEN ? AND ?""",
                    (uid, semana_inicio.isoformat(), semana_fim.isoformat())
                ).fetchone()
                
                if not row or (row["rec"] == 0 and row["desp"] == 0):
                    continue
                    
                saldo = row["rec"] - row["desp"]
                sinal = "📈" if saldo >= 0 else "📉"
                msg = (
                    f"{sinal} Semana: R$ {row['desp']:.2f} gastos, "
                    f"R$ {row['rec']:.2f} recebidos. "
                    f"Saldo: R$ {saldo:+.2f}"
                )
                
                try:
                    # Bugfix: O Push Notification agora recebe um Dicionário de Payload
                    from push_notifications import _disparar_push_usuario
                    payload = {
                        "title": "Resumo Semanal 📊",
                        "body": msg,
                        "icon": "/static/icons/icon-192.png",
                        "url": "/dashboard"
                    }
                    _disparar_push_usuario(uid, payload)
                except Exception as push_err:
                    _log.warning('[backup_scheduler] Erro em _disparar_push_usuario(uid, payload): %s', push_err)
                    _log.error("[Scheduler] Erro ao enviar Push do Resumo Semanal: %s", push_err)
                    
    except Exception as e:
        _log.warning('[backup_scheduler] Erro em _log.error([Scheduler] Erro ao enviar Push do Resum: %s', e)
        _log.error("[Scheduler] Erro no resumo semanal: %s", e)


# ── v26: Job de aporte automático em metas ────────────────────────────────

def job_aporte_automatico_metas():
    """Executa aportes automáticos configurados nas metas."""
    from database import get_db_connection, DB_PATH
    from datetime import date
    import os
    if not os.path.exists(DB_PATH):
        return

    try:
        with get_db_connection() as conn:
            regras = conn.execute(
                """SELECT a.*, m.nome AS meta_nome, m.valor_alvo, m.valor_atual
                   FROM metas_aportes_auto a
                   JOIN metas m ON m.id = a.meta_id
                   WHERE a.ativo=1 AND m.ativa=1"""
            ).fetchall()
            for r in regras:
                uid = r["usuario_id"]
                meta_id = r["meta_id"]
                tipo = r["tipo"]
                valor = 0
                if tipo == "fixo" and r["valor"]:
                    valor = int(r["valor"])
                elif tipo == "percentual" and r["percentual"]:
                    row_saldo = conn.execute(
                        "SELECT COALESCE(SUM(saldo_atual),0) AS s FROM contas WHERE usuario_id=?",
                        (uid,)
                    ).fetchone()
                    saldo = float(row_saldo["s"] or 0)
                    valor = int(saldo * (r["percentual"] / 100))
                if valor <= 0:
                    continue
                conn.execute(
                    """INSERT INTO metas_aportes (meta_id, usuario_id, valor, data, nota)
                       VALUES (?,?,?,?,?)""",
                    (meta_id, uid, valor, date.today().isoformat(), "Aporte automático")
                )
                # Recalcular meta
                conn.execute(
                    """UPDATE metas SET valor_atual = (
                        SELECT COALESCE(SUM(valor),0) FROM metas_aportes
                        WHERE meta_id=? AND usuario_id=?
                    ) WHERE id=?""",
                    (meta_id, uid, meta_id)
                )
                _log.info("[Scheduler] Aporte automático R$ %.2f na meta '%s' do usuário %d",
                         valor/100, r["meta_nome"], uid)
            conn.commit()
    except Exception as e:
        _log.warning('[backup_scheduler] Erro em conn.commit(): %s', e)
        _log.error("[Scheduler] Erro no aporte automático: %s", e)


# ── Jobs do Telegram ─────────────────────────────────────────────────

def job_telegram_vencimentos():
    """Roda diariamente às 8h: avisa sobre vencimentos do dia e próximos 3 dias."""
    try:
        from telegram_bot import notificar_vencimentos_telegram
        notificar_vencimentos_telegram()
    except Exception as e:
        _log.warning('[backup_scheduler] Erro em notificar_vencimentos_telegram(): %s', e)
        _log.error("[Scheduler] Telegram vencimentos: %s", e)


def job_telegram_resumo_semanal():
    """Roda toda segunda-feira às 8h junto com o push."""
    try:
        from telegram_bot import notificar_resumo_semanal_telegram
        notificar_resumo_semanal_telegram()
    except Exception as e:
        _log.warning('[backup_scheduler] Erro em notificar_resumo_semanal_telegram(): %s', e)
        _log.error("[Scheduler] Telegram resumo semanal: %s", e)