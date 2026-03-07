FROM python:3.11-slim

# Evita que o Python grave arquivos .pyc no disco e força a exibição imediata dos logs no terminal
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && apt-get install -y \
    gcc \
    libffi-dev \
    libssl-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Boas práticas de segurança: criar e usar um usuário não-root
# Cria /data (ponto de montagem do volume Railway) com permissões corretas
RUN useradd -m appuser \
    && chown -R appuser /app \
    && mkdir -p /var/data \
    && chown appuser /var/data
USER appuser

# Caminho padrão do banco de dados — aponta para o volume persistente do Railway.
# Pode ser sobrescrito via variável de ambiente DB_PATH.
ENV DB_PATH=/var/data/controle_financeiro.db

EXPOSE 8000

CMD ["sh", "-c", "gunicorn app:app --bind 0.0.0.0:${PORT:-8000} --workers 1 --timeout 120 --log-level info"]