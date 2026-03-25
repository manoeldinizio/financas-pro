FROM python:3.11-slim

# Evita que o Python grave arquivos .pyc no disco e força a exibição imediata dos logs no terminal
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && apt-get install -y \
    gcc \
    libffi-dev \
    libssl-dev \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Garante que o diretório /var/data exista na imagem base
# O Volume do Railway será montado aqui e sobrescreverá este diretório
RUN mkdir -p /var/data

# Caminho padrão do banco de dados — aponta para o volume persistente do Railway.
# Pode ser sobrescrito via variável de ambiente DB_PATH.
ENV DB_PATH=/var/data/controle_financeiro.db

EXPOSE 8000

# Healthcheck: verifica se o app respondeu na rota /health (definida no app.py)
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
  CMD curl -f http://localhost:${PORT:-8000}/health || exit 1

CMD ["sh", "-c", "gunicorn app:app --bind 0.0.0.0:${PORT:-8000} --workers 2 --worker-class gthread --threads 2 --timeout 120 --log-level info"]
