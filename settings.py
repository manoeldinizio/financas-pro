import os
import secrets
from pathlib import Path

def _is_production() -> bool:
    v = (os.environ.get("PRODUCTION") or "").strip().lower()
    if v in ("1", "true", "yes", "y", "on"):
        return True
    env = (os.environ.get("FLASK_ENV") or os.environ.get("ENV") or "").strip().lower()
    return env == "production"

_env_secret = os.environ.get("SECRET_KEY")

if _env_secret:
    APP_SECRET = _env_secret
else:
    if _is_production():
        raise RuntimeError(
            "SECRET_KEY não configurada! Em produção, defina a variável de "
            "ambiente SECRET_KEY para garantir que as sessões e tokens CSRF "
            "permaneçam estáveis e seguros."
        )
        
    # FIX ERRO-003: Persiste a chave em arquivo para dev (evita invalidar sessões a cada restart)
    _SECRET_FILE = Path(__file__).parent / ".secret_key"
    if _SECRET_FILE.exists():
        APP_SECRET = _SECRET_FILE.read_text(encoding="utf-8").strip()
    else:
        APP_SECRET = secrets.token_hex(32)
        try:
            _SECRET_FILE.write_text(APP_SECRET, encoding="utf-8")
        except Exception as e:
            import logging
            logging.getLogger(__name__).warning(
                f"Aviso: Não foi possível salvar a SECRET_KEY no disco ({e}). "
                f"A aplicação irá gerar uma nova a cada reinicialização. Defina a variável de ambiente SECRET_KEY."
            )

APP_VERSION = "v36-final"  # BUG-020 FIX: versão unificada

# ── Cache ──────────────────────────────────────────────────────────────────
CACHE_TYPE = os.environ.get("CACHE_TYPE", "SimpleCache")
CACHE_DEFAULT_TIMEOUT = int(os.environ.get("CACHE_DEFAULT_TIMEOUT", "300"))
CACHE_REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")

# ── Backup Google Drive ────────────────────────────────────────────────────
BACKUP_GDRIVE_CREDENTIALS = os.environ.get("GDRIVE_CREDENTIALS_JSON", "")
BACKUP_GDRIVE_FOLDER_ID = os.environ.get("GDRIVE_FOLDER_ID", "")

# ── VAPID Push Notifications ───────────────────────────────────────────────
VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "")
VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "")
VAPID_CLAIMS_EMAIL = os.environ.get("VAPID_CLAIMS_EMAIL", "admin@financaspro.app")

# ── Cotações via Brapi ─────────────────────────────────────────────────────
BRAPI_TOKEN = os.environ.get("BRAPI_TOKEN", "")

# ── E-mail para recuperação de senha ───────────────────────────────────────
SMTP_HOST     = os.environ.get("SMTP_HOST", "")
SMTP_PORT     = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER     = os.environ.get("SMTP_USER", "")
SMTP_PASS     = os.environ.get("SMTP_PASS", "")
SMTP_FROM     = os.environ.get("SMTP_FROM", "noreply@financaspro.app")
# SMTP_USE_SSL=true → conexão SSL direta (porta 465); false → STARTTLS (porta 587)
SMTP_USE_SSL  = os.environ.get("SMTP_USE_SSL", "false").strip().lower() in ("1", "true", "yes")

# ── Múltiplas moedas ───────────────────────────────────────────────────────
MOEDA_PADRAO  = os.environ.get("MOEDA_PADRAO", "BRL")

# ── Open Finance (Pluggy) ──────────────────────────────────────────────────
PLUGGY_CLIENT_ID     = os.environ.get("PLUGGY_CLIENT_ID", "")
PLUGGY_CLIENT_SECRET = os.environ.get("PLUGGY_CLIENT_SECRET", "")

# ── Google Sheets ──────────────────────────────────────────────────────────
GSHEETS_CREDENTIALS = os.environ.get("GSHEETS_CREDENTIALS_JSON", "")
GSHEETS_SPREADSHEET_ID = os.environ.get("GSHEETS_SPREADSHEET_ID", "")

# ── Telegram Bot ───────────────────────────────────────────────────────────
TELEGRAM_BOT_TOKEN  = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_WEBHOOK_SECRET = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")
# URL base do app (necessária para registrar o webhook no Telegram)
APP_BASE_URL = os.environ.get("APP_BASE_URL", "")

# ── IA: Chaves de API (lidas centralizadamente para status no painel) ──────
OPENAI_API_KEY     = os.environ.get("OPENAI_API_KEY", "").strip()
GEMINI_API_KEY     = os.environ.get("GEMINI_API_KEY", "").strip()
ANTHROPIC_API_KEY  = os.environ.get("ANTHROPIC_API_KEY", "").strip()

# ── Logging do sistema ─────────────────────────────────────────────────────
# LOG_DIR: pasta onde os arquivos .log são gerados. Forçamos o volume /var/data para o Railway não dar erro.
LOG_DIR       = os.environ.get("LOG_DIR", "/var/data/logs")
# LOG_LEVEL: DEBUG | INFO | WARNING | ERROR (padrão: INFO em prod, DEBUG em dev)
LOG_LEVEL     = os.environ.get("LOG_LEVEL", "DEBUG" if not os.environ.get("PRODUCTION") else "INFO")
# LOG_MAX_DAYS: quantos dias de arquivos rotativos manter (padrão: 30)
LOG_MAX_DAYS  = int(os.environ.get("LOG_MAX_DAYS", "30"))

# ── Controlo de Acesso e Registo ───────────────────────────────────────────
# INVITE_CODE: se definido, o formulário de cadastro exigirá este código.
# Deixe vazio ("") para desabilitar a verificação (qualquer um pode se cadastrar).
INVITE_CODE     = os.environ.get("INVITE_CODE", "").strip()
# REGISTRO_ABERTO: se "false" E INVITE_CODE vazio, o cadastro fica completamente bloqueado.
# Se INVITE_CODE estiver definido, esta variável é ignorada (o código funciona como porta).
# Para bloquear totalmente: defina REGISTRO_ABERTO=false E não defina INVITE_CODE.
# Para acesso por convite: defina INVITE_CODE=seu-codigo-secreto.
REGISTRO_ABERTO = os.environ.get("REGISTRO_ABERTO", "true").strip().lower() in ("1", "true", "yes")