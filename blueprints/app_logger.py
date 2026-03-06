"""
blueprints/app_logger.py — FinançasPro v38
Sistema centralizado de logging estruturado.

Funcionalidades:
  - Arquivo de log rotativo diário (30 dias de retenção)
  - Formato legível: timestamp | nível | módulo | IP | user_id | método + rota | mensagem
  - Middleware de tempo de resposta por request (slow request ≥ 500 ms)
  - Error handlers globais (404 / 500) com log detalhado
  - Endpoint admin /admin/logs para visualizar e baixar o arquivo

Configuração via variáveis de ambiente:
  LOG_DIR         — pasta dos arquivos de log (padrão: ./logs/)
  LOG_LEVEL       — nível de log (padrão: INFO; DEBUG em dev)
  LOG_MAX_DAYS    — dias de retenção (padrão: 30)
  LOG_TO_CONSOLE  — "true" também emite logs no stdout (padrão: true)
"""
from __future__ import annotations

import logging
import os
import time
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Optional

from flask import Flask, g, jsonify, request

# ─────────────────────────────────────────────────────────────────────────────
# Configurações
# ─────────────────────────────────────────────────────────────────────────────

LOG_DIR = os.environ.get("LOG_DIR") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs"
)
LOG_LEVEL_STR = os.environ.get("LOG_LEVEL", "").strip().upper() or "INFO"
LOG_MAX_DAYS  = int(os.environ.get("LOG_MAX_DAYS", "30"))
LOG_TO_CONSOLE = os.environ.get("LOG_TO_CONSOLE", "true").strip().lower() not in ("0", "false", "no")

_LOG_FILE = os.path.join(LOG_DIR, "financas.log")

# Limiar de requisição lenta (ms)
_SLOW_REQUEST_MS = 500

# ─────────────────────────────────────────────────────────────────────────────
# Formatter customizado
# ─────────────────────────────────────────────────────────────────────────────

class _FinancasFormatter(logging.Formatter):
    """Formato fixo e legível para diagnóstico rápido.

    Exemplo de linha:
      2026-03-06 19:45:00,123 | ERROR   | auth          | 189.2.3.4 | uid=5 | POST /login | Senha inválida para user@email.com
    """
    _FMT = "{asctime} | {levelname:<7} | {name:<20} | {ip:<15} | uid={uid:<4} | {method} {path} | {message}"

    def format(self, record: logging.LogRecord) -> str:
        # Injeta campos de contexto de request (disponíveis dentro do request context)
        try:
            record.ip     = getattr(g, "_log_ip", "—")
            record.uid    = getattr(g, "_log_uid", "—")
            record.method = getattr(g, "_log_method", "—")
            record.path   = getattr(g, "_log_path", "—")
        except RuntimeError:
            # Fora do contexto de request (scheduler, startup etc.)
            record.ip     = "—"
            record.uid    = "—"
            record.method = "—"
            record.path   = "—"
        record.name = record.name.replace("blueprints.", "")[:20]
        self._style._fmt = self._FMT
        return super().format(record)


# ─────────────────────────────────────────────────────────────────────────────
# Inicialização
# ─────────────────────────────────────────────────────────────────────────────

def init_logging(app: Flask) -> None:
    """Configura handlers e integra ao ciclo de vida do Flask.

    Deve ser chamado UMA vez em app.py, antes de qualquer blueprint.
    """
    _garantir_pasta_logs()

    nivel = getattr(logging, LOG_LEVEL_STR, logging.INFO)
    formatter = _FinancasFormatter(style="{")

    # ── Handler de arquivo rotativo (diário, 30 dias) ────────────────────
    file_handler = TimedRotatingFileHandler(
        _LOG_FILE,
        when="midnight",
        interval=1,
        backupCount=LOG_MAX_DAYS,
        encoding="utf-8",
        utc=False,
    )
    file_handler.setFormatter(formatter)
    file_handler.setLevel(nivel)

    # ── Handler de console ───────────────────────────────────────────────
    handlers = [file_handler]
    if LOG_TO_CONSOLE:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        console_handler.setLevel(nivel)
        handlers.append(console_handler)

    # ── Configura root logger ────────────────────────────────────────────
    root = logging.getLogger()
    root.setLevel(nivel)
    # Remove handlers duplicados (evita problema ao reiniciar em dev)
    for h in root.handlers[:]:
        root.removeHandler(h)
    for h in handlers:
        root.addHandler(h)

    # Suprime logs muito verbosos de terceiros
    for lib in ("werkzeug", "urllib3", "apscheduler.executors", "apscheduler.scheduler"):
        logging.getLogger(lib).setLevel(logging.WARNING)

    # ── Middleware de request ────────────────────────────────────────────
    @app.before_request
    def _log_request_start() -> None:
        g._log_start   = time.perf_counter()
        g._log_ip      = (
            request.environ.get("HTTP_X_FORWARDED_FOR", request.remote_addr) or "—"
        ).split(",")[0].strip()
        g._log_method  = request.method
        g._log_path    = request.path
        # user_id injetado após autenticação (ver abaixo)
        g._log_uid     = "—"

    @app.after_request
    def _log_request_end(resp):
        try:
            from flask_login import current_user
            if current_user and current_user.is_authenticated:
                g._log_uid = str(current_user.id)
        except Exception:
            pass

        elapsed_ms = int((time.perf_counter() - getattr(g, "_log_start", time.perf_counter())) * 1000)

        log = logging.getLogger("request")
        nivel_req = logging.WARNING if elapsed_ms >= _SLOW_REQUEST_MS else logging.DEBUG

        # Não logar /health (muito frequente no Railway) nem assets
        if request.path not in ("/health",) and not request.path.startswith("/static"):
            log.log(
                nivel_req,
                "%s %s → %d (%dms)",
                request.method, request.path, resp.status_code, elapsed_ms,
            )
        return resp

    # ── Error handlers ───────────────────────────────────────────────────
    @app.errorhandler(404)
    def _handle_404(e):
        _log = logging.getLogger("http")
        _log.info("404 — %s %s", request.method, request.path)
        from flask import render_template as _rt
        try:
            return _rt("404.html"), 404
        except Exception:
            return jsonify({"erro": "Página não encontrada."}), 404

    @app.errorhandler(500)
    def _handle_500(e):
        _log = logging.getLogger("http")
        _log.exception("500 — %s %s | Exceção: %s", request.method, request.path, e)
        from flask import render_template as _rt
        try:
            return _rt("500.html"), 500
        except Exception:
            return jsonify({"erro": "Erro interno no servidor. Verifique os logs."}), 500

    @app.errorhandler(403)
    def _handle_403(e):
        logging.getLogger("http").warning("403 — acesso negado: %s %s", request.method, request.path)
        from flask import render_template as _rt
        try:
            return _rt("403.html"), 403
        except Exception:
            return jsonify({"erro": "Acesso negado."}), 403

    app.logger.info("[Logger] Sistema de logs iniciado → %s (nível: %s)", _LOG_FILE, LOG_LEVEL_STR)


def _garantir_pasta_logs() -> None:
    try:
        Path(LOG_DIR).mkdir(parents=True, exist_ok=True)
    except Exception as e:
        # Fallback para /tmp se não conseguir criar a pasta
        global LOG_DIR, _LOG_FILE
        LOG_DIR = os.path.join(os.path.join(os.sep, "tmp"), "financas_logs")
        Path(LOG_DIR).mkdir(parents=True, exist_ok=True)
        _LOG_FILE = os.path.join(LOG_DIR, "financas.log")


# ─────────────────────────────────────────────────────────────────────────────
# Utilitários exportados
# ─────────────────────────────────────────────────────────────────────────────

def get_log_path() -> str:
    """Retorna o caminho completo do arquivo de log atual."""
    return _LOG_FILE


def get_log_dir() -> str:
    return LOG_DIR


def listar_arquivos_log() -> list[dict]:
    """Retorna lista de arquivos de log existentes com metadados."""
    import glob
    from datetime import datetime as _dt

    arquivos = []
    for path in sorted(glob.glob(os.path.join(LOG_DIR, "financas.log*")), reverse=True):
        try:
            stat = os.stat(path)
            arquivos.append({
                "nome":         os.path.basename(path),
                "path":         path,
                "tamanho_kb":   round(stat.st_size / 1024, 1),
                "modificado_em": _dt.fromtimestamp(stat.st_mtime).strftime("%d/%m/%Y %H:%M"),
            })
        except Exception:
            pass
    return arquivos


def ler_ultimas_linhas(n: int = 500, nivel_filtro: Optional[str] = None) -> list[str]:
    """Lê as últimas N linhas do log atual, com filtro opcional por nível."""
    try:
        with open(_LOG_FILE, "r", encoding="utf-8", errors="replace") as f:
            linhas = f.readlines()
        if nivel_filtro:
            nivel_filtro = nivel_filtro.upper()
            linhas = [l for l in linhas if f"| {nivel_filtro}" in l or nivel_filtro == "ALL"]
        return [l.rstrip() for l in linhas[-n:]]
    except FileNotFoundError:
        return ["(arquivo de log ainda não foi criado — nenhum evento registrado)"]
    except Exception as e:
        return [f"(erro ao ler log: {e})"]
