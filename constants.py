"""
FIX CODE-003 v36: Constantes mágicas centralizadas.
Importar com: from constants import ConfiguracoesPadrao
"""


class ConfiguracoesPadrao:
    """Constantes de configuração padrão do FinançasPro."""

    # Orçamento e alertas
    ALERTA_ORCAMENTO_PCT = 90       # % do orçamento para disparar alerta
    ALERTA_LIMITE_CARTAO_PCT = 85   # % do limite do cartão para alerta

    # Reserva de emergência (meses de despesas)
    RESERVA_MESES = 6

    # Upload de arquivos
    MAX_UPLOAD_MB = 8

    # Cache
    CACHE_TIMEOUT = 300             # segundos (5 min)
    CACHE_DASHBOARD_TIMEOUT = 300   # segundos

    # Paginação
    LANCAMENTOS_PER_PAGE = 50
    EXTRATO_PER_PAGE = 100

    # Recorrentes
    RECORRENTES_MESES_FUTURO = 3    # quantos meses à frente gerar

    # Score financeiro
    SCORE_MAX = 1000
    SCORE_EXCELENTE = 800
    SCORE_BOM = 600
    SCORE_REGULAR = 400

    # Telegram
    TELEGRAM_TIMEOUT_CONNECT = 5    # segundos
    TELEGRAM_TIMEOUT_READ = 30      # segundos

    # Gemini / IA
    GEMINI_MAX_OUTPUT_TOKENS = 500
    GEMINI_TEMPERATURE = 0.2
    GEMINI_RETRY_DELAYS = [3, 8, 20]  # segundos de espera entre tentativas 429

    # Senha
    SENHA_MIN_LENGTH = 8
