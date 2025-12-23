FROM python:3.11-slim

# System deps: ffmpeg + certs (para https) + tini (opcional)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Instalar deps
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copiar app
COPY . .

# Variables útiles
ENV PYTHONUNBUFFERED=1
ENV PORT=8080

# Render/Railway/Fly suelen inyectar PORT
EXPOSE 8080

# Gunicorn (aumenta timeout porque tu proceso puede tardar minutos)
CMD ["gunicorn", "-w", "2", "-b", "0.0.0.0:8080", "--timeout", "600", "app:app"]
