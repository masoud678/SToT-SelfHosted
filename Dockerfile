# SToT self-hosted image. Build:  docker compose build
FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    APP_ENV=production \
    SELFHOSTED=true \
    DATA_DIR=/app/data \
    RESEARCH_DATA_DIR=/app/research_data \
    MODELS_DIR=/app/models \
    HF_HOME=/app/models/hf \
    XDG_CACHE_HOME=/tmp/cache \
    HOST=0.0.0.0 \
    PORT=8000

WORKDIR /app

# Runtime dependencies only (no test tools). Versions are pinned in requirements.txt.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Application code (no .env, data, research data, tests or previews: see .dockerignore)
COPY app ./app
COPY static ./static
COPY legal ./legal
COPY admin_ui ./admin_ui
COPY tools ./tools
COPY schemas ./schemas
COPY run.py .

# Unprivileged user; only the mounted volumes are writable.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app \
 && mkdir -p /app/data /app/research_data /app/models /backups \
 && chown -R app:app /app/data /app/research_data /app/models /backups
USER app

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import urllib.request,sys;sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz',timeout=4).status==200 else 1)"

# One process: the job queue, worker and rate limiter are in-process (see SECURITY.md).
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--no-access-log"]
