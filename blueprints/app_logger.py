"""
blueprints/app_logger.py — FinançasPro v53-stable
Sistema centralizado de logging estruturado.

Funcionalidades:
  - Arquivo de log rotativo diário (30 dias de retenção)
  - Formato legível: timestamp | nível | módulo | IP | user_id | método + rota | mensagem
  - Formato JSON estruturado em produção (LOG_FORMAT=json)
  - Middleware de tempo de resposta por request (slow request ≥ 500 ms)
  - Error handlers globais (404 / 500 / 403 / 429) com log detalhado
  - Mascaramento de dados sensíveis (Senhas/Tokens) na URL
  - Leitura assíncrona O(N) para poupança de memória
  - Integração com Sentry (se SENTRY_DSN configurado)
"""
from __future__ import annotations

import logging
import os
import time
import re
import tempfile
import threading
import sys
from collections import deque
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import Optional

from flask import Flask, g, jsonify, request
from flask.signals import got_request_exception
from werkzeug.exceptions import HTTPException
import json

# ─────────────────────────────────────────────────────────────────────────────
# Configurações
# ─────────────────────────────────────────────────────────────────────────────

_LOG_LEVEL_STR = os.environ.get("LOG_LEVEL", "").strip().upper() or "INFO"
_LOG_MAX_DAYS  = int(os.environ.get("LOG_MAX_DAYS", "30"))
_LOG_TO_CONSOLE = os.environ.get("LOG_TO_CONSOLE", "true").strip().lower() not in ("0", "false", "no")
# LOG_FORMAT: "text" (padrão, legível) ou "json" (estruturado, recomendado para produção)
_LOG_FORMAT = os.environ.get("LOG_FORMAT", "text").strip().lower()

_DEFAULT_LOG_DIR = os.environ.get("LOG_DIR") or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs"
)

_cfg: dict = {
    "log_dir":  _DEFAULT_LOG_DIR,
    "log_file": os.path.join(_DEFAULT_LOG_DIR, "financas.log"),
}

_SLOW_REQUEST_MS = 500


class _FinancasFormatter(logging.Formatter):
    _FMT = "{asctime} | {levelname:<7} | {name:<20} | {ip:<15} | uid={uid:<4} | {method} {path} | {message}"

    def format(self, record: logging.LogRecord) -> str:
        try:
            record.ip     = getattr(g, "_log_ip", "—")
            record.uid    = getattr(g, "_log_uid", "—")
            record.method = getattr(g, "_log_method", "—")
            record.path   = getattr(g, "_log_path", "—")
        except RuntimeError:
            record.ip     = "—"
            record.uid    = "—"
            record.method = "—"
            record.path   = "—"

        record.name = record.name.replace("blueprints.", "")[:20]
        self._style._fmt = self._FMT
        return super().format(record)


class _JsonFormatter(logging.Formatter):
    """Formatter JSON estruturado para produção.

    Cada linha de log é um objeto JSON com campos padronizados,
    compatível com ferramentas como ELK, Datadog, CloudWatch, etc.
    """

    def format(self, record: logging.LogRecord) -> str:
        try:
            ip     = getattr(g, "_log_ip", "—")
            uid    = getattr(g, "_log_uid", "—")
            method = getattr(g, "_log_method", "—")
            path   = getattr(g, "_log_path", "—")
        except RuntimeError:
            ip = uid = method = path = "—"

        log_entry = {
            "timestamp": self.formatTime(record, self.datefmt),
            "level": record.levelname,
            "logger": record.name.replace("blueprints.", "")[:40],
            "message": record.getMessage(),
            "ip": ip,
            "uid": uid,
            "method": method,
            "path": path,
            "module": record.module,
            "funcName": record.funcName,
            "lineno": record.lineno,
        }

        if record.exc_info and record.exc_info[0] is not None:
            log_entry["exception"] = self.formatException(record.exc_info)

        if hasattr(record, "elapsed_ms"):
            log_entry["elapsed_ms"] = record.elapsed_ms

        return json.dumps(log_entry, ensure_ascii=False, default=str)


def _init_sentry(app: Flask) -> None:
    """Inicializa Sentry se SENTRY_DSN estiver configurado."""
    sentry_dsn = os.environ.get("SENTRY_DSN", "").strip()
    if not sentry_dsn:
        return
    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
        from sentry_sdk.integrations.logging import LoggingIntegration

        sentry_logging = LoggingIntegration(
            level=logging.INFO,
            event_level=logging.ERROR,
        )
        sentry_sdk.init(
            dsn=sentry_dsn,
            integrations=[FlaskIntegration(), sentry_logging],
            traces_sample_rate=float(os.environ.get("SENTRY_TRACES_RATE", "0.1")),
            environment=os.environ.get("SENTRY_ENVIRONMENT", "production"),
            release=os.environ.get("SENTRY_RELEASE", ""),
            send_default_pii=False,
        )
        app.logger.info("[Sentry] Monitoramento ativado (DSN configurado)")
    except ImportError:
        app.logger.warning("[Sentry] sentry-sdk não instalado. Instale com: pip install sentry-sdk[flask]")
    except Exception as e:
        app.logger.warning("[Sentry] Falha ao inicializar: %s", e)


def init_logging(app: Flask) -> None:
    _garantir_pasta_logs()

    nivel = getattr(logging, _LOG_LEVEL_STR, logging.INFO)

    # Seleciona formatter baseado na configuração
    if _LOG_FORMAT == "json":
        formatter = _JsonFormatter()
    else:
        formatter = _FinancasFormatter(style="{")

    file_handler = TimedRotatingFileHandler(
        _cfg["log_file"],
        when="midnight",
        interval=1,
        backupCount=_LOG_MAX_DAYS,
        encoding="utf-8",
        utc=False,
    )
    file_handler.setFormatter(formatter)
    file_handler.setLevel(nivel)

    handlers = [file_handler]
    if _LOG_TO_CONSOLE:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        console_handler.setLevel(nivel)
        handlers.append(console_handler)

    root = logging.getLogger()
    root.setLevel(nivel)

    for h in root.handlers[:]:
        root.removeHandler(h)
    for h in handlers:
        root.addHandler(h)

    for lib in ("werkzeug", "urllib3", "apscheduler.executors", "apscheduler.scheduler"):
        logging.getLogger(lib).setLevel(logging.WARNING)

    prev_sys_hook = sys.excepthook
    def _log_sys_exception(exc_type, exc_value, exc_tb):
        logging.getLogger("fatal").critical("Exceção fora do ciclo Flask", exc_info=(exc_type, exc_value, exc_tb))
        if prev_sys_hook and prev_sys_hook is not _log_sys_exception:
            prev_sys_hook(exc_type, exc_value, exc_tb)
    sys.excepthook = _log_sys_exception

    if hasattr(threading, 'excepthook'):
        prev_thread_hook = threading.excepthook
        def _log_thread_exception(args):
            logging.getLogger("fatal.thread").critical(
                "Exceção em thread %s", getattr(args.thread, 'name', 'desconhecida'),
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )
            if prev_thread_hook and prev_thread_hook is not _log_thread_exception:
                prev_thread_hook(args)
        threading.excepthook = _log_thread_exception

    @got_request_exception.connect_via(app)
    def _capture_request_exception(sender, exception, **extra):
        logging.getLogger("request.exception").exception(
            "Exceção capturada pelo sinal global: %s %s | uid=%s | %s",
            request.method, request.path, getattr(g, '_log_uid', '—'), exception,
        )

    @app.before_request
    def _log_request_start() -> None:
        g._log_start   = time.perf_counter()
        g._log_ip      = (request.environ.get("HTTP_X_FORWARDED_FOR", request.remote_addr) or "—").split(",")[0].strip()
        g._log_method  = request.method

        # Mascaramento de Segredos na URL
        safe_path = request.full_path if request.query_string else request.path
        safe_path = re.sub(r'(senha|password|token|key|codigo)=([^&]+)', r'\1=***', safe_path, flags=re.IGNORECASE)

        g._log_path    = safe_path.rstrip("?")
        g._log_uid     = "—"

    @app.teardown_request
    def _log_unhandled_exception(exc) -> None:
        """Captura exceções não tratadas que escapam dos blueprints."""
        if exc is not None:
            logging.getLogger("unhandled").exception(
                "Exceção não tratada: %s %s | uid=%s | %s",
                request.method, request.path,
                getattr(g, "_log_uid", "—"),
                exc,
            )

    @app.after_request
    def _log_request_end(resp):
        try:
            from flask_login import current_user
            if current_user and current_user.is_authenticated:
                g._log_uid = str(current_user.id)
        except (ValueError, TypeError):
            pass

        elapsed_ms = int((time.perf_counter() - getattr(g, "_log_start", time.perf_counter())) * 1000)
        log = logging.getLogger("request")
        nivel_req = logging.WARNING if elapsed_ms >= _SLOW_REQUEST_MS else logging.DEBUG

        if request.path not in ("/health",) and not request.path.startswith("/static"):
            log.log(
                nivel_req,
                "%s %s → %d (%dms)",
                request.method, request.path, resp.status_code, elapsed_ms,
            )
            # Log extra para erros HTTP (4xx / 5xx) — facilita depuração
            if resp.status_code >= 400:
                logging.getLogger("http.error").warning(
                    "%s %s → %d | uid=%s | ip=%s | elapsed=%dms",
                    request.method, request.path, resp.status_code,
                    getattr(g, "_log_uid", "—"),
                    getattr(g, "_log_ip", "—"),
                    elapsed_ms,
                )
        return resp

    @app.errorhandler(404)
    def _handle_404(e):
        logging.getLogger("http").info("404 — %s %s", request.method, request.path)
        from flask import render_template as _rt
        try:
            return _rt("404.html"), 404
        except Exception:
            return jsonify({"erro": "Página não encontrada."}), 404

    @app.errorhandler(500)
    def _handle_500(e):
        logging.getLogger("http").exception("500 — %s %s | %s", request.method, request.path, e)
        from flask import render_template as _rt
        try:
            return _rt("500.html"), 500
        except Exception:
            return jsonify({"erro": "Erro interno. Verifique os logs."}), 500

    @app.errorhandler(403)
    def _handle_403(e):
        logging.getLogger("http").warning("403 — %s %s", request.method, request.path)
        from flask import render_template as _rt
        try:
            return _rt("403.html"), 403
        except Exception:
            return jsonify({"erro": "Acesso negado."}), 403

    @app.errorhandler(429)
    def _handle_429(e):
        logging.getLogger("http").warning("429 — %s %s", request.method, request.path)
        from flask import render_template as _rt
        try:
            return _rt("429.html"), 429
        except Exception:
            return jsonify({"erro": "Muitas requisições. Tente mais tarde."}), 429

    @app.errorhandler(Exception)
    def _handle_any_exception(e):
        if isinstance(e, HTTPException):
            return e
        logging.getLogger("fatal.http").exception("Falha global não tratada: %s %s | %s", request.method, request.path, e)
        from flask import render_template as _rt
        try:
            return _rt("500.html"), 500
        except Exception:
            return jsonify({"erro": "Erro interno. Verifique os logs."}), 500

    # Inicializa Sentry (se configurado)
    _init_sentry(app)

    app.logger.info("[Logger] Sistema de logs iniciado → %s (nível: %s, formato: %s)", _cfg["log_file"], _LOG_LEVEL_STR, _LOG_FORMAT)


def _garantir_pasta_logs() -> None:
    try:
        Path(_cfg["log_dir"]).mkdir(parents=True, exist_ok=True)
    except (IOError, OSError, PermissionError):
        fallback_dir = os.path.join(tempfile.gettempdir(), "financas_logs")
        try:
            Path(fallback_dir).mkdir(parents=True, exist_ok=True)
        except (IOError, OSError, PermissionError):
            pass
        _cfg["log_dir"]  = fallback_dir
        _cfg["log_file"] = os.path.join(fallback_dir, "financas.log")


def get_log_path() -> str:
    return _cfg["log_file"]


def get_log_dir() -> str:
    return _cfg["log_dir"]


def listar_arquivos_log() -> list:
    import glob
    from datetime import datetime as _dt

    arquivos = []
    for path in sorted(glob.glob(os.path.join(_cfg["log_dir"], "financas.log*")), reverse=True):
        try:
            stat = os.stat(path)
            arquivos.append({
                "nome":          os.path.basename(path),
                "path":          path,
                "tamanho_kb":    round(stat.st_size / 1024, 1),
                "modificado_em": _dt.fromtimestamp(stat.st_mtime).strftime("%d/%m/%Y %H:%M"),
            })
        except (IOError, OSError, FileNotFoundError):
            pass
    return arquivos


def ler_ultimas_linhas(n: int = 500, nivel_filtro: Optional[str] = None) -> list:
    try:
        with open(_cfg["log_file"], "r", encoding="utf-8", errors="replace") as f:
            if nivel_filtro:
                nivel_filtro = f"| {nivel_filtro.upper()}"
                linhas_filtradas = deque(maxlen=n)
                for linha in f:
                    if nivel_filtro in linha:
                        linhas_filtradas.append(linha.rstrip())
                return list(linhas_filtradas)
            else:
                return [l.rstrip() for l in deque(f, maxlen=n)]
    except FileNotFoundError:
        return ["(arquivo de log ainda não foi criado — nenhum evento registrado)"]
    except Exception as e:
        return [f"(erro ao ler log: {e})"]
