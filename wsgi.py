# =============================================================================
# wsgi.py — WSGI entrypoint — FinançasPro
# Compatível com: Railway (Docker), Render, PythonAnywhere, Heroku, etc.
# =============================================================================
import sys
import os

# ── Caminho do projeto (detecta automaticamente) ──────────────────────────────
# Para PythonAnywhere: substitua project_home pelo caminho real, ex:
#   project_home = '/home/manoeldinzio/financas'
# Para Railway/Render/Docker: o diretório de trabalho já é o correto (/app)
project_home = os.path.dirname(os.path.abspath(__file__))
if project_home not in sys.path:
    sys.path.insert(0, project_home)

# ── Carregamento de .env (desenvolvimento local) ──────────────────────────────
# Em produção (Railway, Render), use as variáveis de ambiente do painel.
# Em desenvolvimento local, coloque as variáveis num arquivo .env na raiz.
# python-dotenv é dependência obrigatória (requirements.txt).
from dotenv import load_dotenv
env_path = os.path.join(project_home, '.env')
if os.path.exists(env_path):
    load_dotenv(env_path)

# ── Variáveis padrão de infraestrutura (seguro manter no código) ──────────────
# BUG-029 FIX: Não forçar PRODUCTION=true. Deixar o deploy configurar explicitamente.
# Sem esta variável, settings.py gera uma SECRET_KEY local segura para dev.
# Em produção, defina PRODUCTION=true E SECRET_KEY nas variáveis de ambiente.

if 'SESSION_COOKIE_SAMESITE' not in os.environ:
    os.environ['SESSION_COOKIE_SAMESITE'] = 'Lax'

if 'RUN_SCHEDULER' not in os.environ:
    os.environ['RUN_SCHEDULER'] = '0'

# DB_PATH padrão: volume persistente do Railway/Render em /var/data
# Para PythonAnywhere: /home/SEU_USUARIO/financas_data/controle_financeiro.db
if 'DB_PATH' not in os.environ:
    os.environ['DB_PATH'] = '/var/data/controle_financeiro.db'

# ── Importar app ──────────────────────────────────────────────────────────────
from app import app as application  # noqa
