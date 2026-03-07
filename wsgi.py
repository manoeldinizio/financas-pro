# =============================================================================
# wsgi.py — PythonAnywhere WSGI — FinançasPro v28
# =============================================================================
import sys, os

# ── Caminho do projeto ────────────────────────────────────────────────────
# Substitua SEU_USUARIO pelo seu username do PythonAnywhere (caso use este servidor)
project_home = '/home/SEU_USUARIO/financas'
if project_home not in sys.path:
    sys.path.insert(0, project_home)

# ── SEGURANÇA: Carregando senhas de forma segura ──────────────────────────
# ATENÇÃO: Como este arquivo wsgi.py vai para o GitHub, NUNCA digite suas
# senhas (SECRET_KEY, senhas de email, etc) diretamente nele!
# O código abaixo vai procurar um arquivo oculto chamado ".env" no seu servidor
# e carregar as senhas de lá de forma automática.

try:
    from dotenv import load_dotenv
    env_path = os.path.join(project_home, '.env')
    if os.path.exists(env_path):
        load_dotenv(env_path)
except ImportError:
    pass

# ── Variáveis padrão de infraestrutura (seguro manter no código) ──────────
if 'PRODUCTION' not in os.environ:
    os.environ['PRODUCTION'] = 'true'

if 'SESSION_COOKIE_SAMESITE' not in os.environ:
    os.environ['SESSION_COOKIE_SAMESITE'] = 'Lax'

if 'RUN_SCHEDULER' not in os.environ:
    os.environ['RUN_SCHEDULER'] = '0'

if 'DB_PATH' not in os.environ:
    os.environ['DB_PATH'] = '/home/SEU_USUARIO/financas_data/controle_financeiro.db'

# ── Importar app ──────────────────────────────────────────────────────────
from app import app as application  # noqa