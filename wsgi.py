# =============================================================================
# wsgi.py — PythonAnywhere WSGI — FinançasPro v28
# =============================================================================
import sys, os

# ── Caminho do projeto ────────────────────────────────────────────────────
# Substitua SEU_USUARIO pelo seu username do PythonAnywhere
project_home = '/home/SEU_USUARIO/financas'
if project_home not in sys.path:
    sys.path.insert(0, project_home)

# ── Variáveis obrigatórias ────────────────────────────────────────────────
os.environ['SECRET_KEY']  = 'COLE_AQUI_A_CHAVE_GERADA'
os.environ['DB_PATH']     = '/home/SEU_USUARIO/financas_data/controle_financeiro.db'
os.environ['PRODUCTION']  = 'true'
os.environ['SESSION_COOKIE_SAMESITE'] = 'Lax'

# ── Variáveis opcionais ───────────────────────────────────────────────────
os.environ['VAPID_PRIVATE_KEY']  = ''   # push notifications
os.environ['VAPID_PUBLIC_KEY']   = ''
os.environ['VAPID_CLAIMS_EMAIL'] = 'voce@email.com'
os.environ['BRAPI_TOKEN']        = ''   # cotações em tempo real

# v26: E-mail (recuperação de senha)
os.environ['SMTP_HOST'] = ''            # ex: smtp.gmail.com
os.environ['SMTP_PORT'] = '587'
os.environ['SMTP_USER'] = ''            # seu e-mail
os.environ['SMTP_PASS'] = ''            # senha de app
os.environ['SMTP_FROM'] = 'noreply@financaspro.app'

# v26: IA Claude (opcional — alternativa ao OpenAI/Gemini)
os.environ['ANTHROPIC_API_KEY'] = ''

# Scheduler (não usar no plano gratuito — use Scheduled Tasks no painel)
os.environ['RUN_SCHEDULER'] = '0'

# v27: Telegram Bot (opcional — deixe vazio para desativar)
os.environ['TELEGRAM_BOT_TOKEN']      = ''   # token do BotFather
os.environ['TELEGRAM_WEBHOOK_SECRET'] = ''   # string secreta arbitrária
os.environ['APP_BASE_URL']            = ''   # ex: https://meuapp.pythonanywhere.com

# ── Importar app ──────────────────────────────────────────────────────────
from app import app as application  # noqa
