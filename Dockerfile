FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    DEBUG=False SQLITE_PATH=/app/data/db.sqlite3 MEDIA_ROOT=/app/media \
    STATIC_ROOT=/app/staticfiles GUNICORN_BIND=0.0.0.0:8000
WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --gid 10001 jobcrm \
    && useradd --uid 10001 --gid jobcrm --no-create-home jobcrm \
    && mkdir -p /app/data /app/media /app/backups /app/staticfiles \
    && chmod 0700 /app/data /app/media /app/backups \
    && chown jobcrm:jobcrm /app/data /app/media /app/backups
COPY . .
# Ephemeral build-only key, never embedded in a layer or inherited at runtime.
RUN python -c 'import os; from django.core.management.utils import get_random_secret_key; os.environ.update(DJANGO_SETTINGS_MODULE="config.settings", SECRET_KEY=get_random_secret_key(), ALLOWED_HOSTS="localhost"); import django; django.setup(); from django.core.management import call_command; call_command("collectstatic", interactive=False)'
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "scripts/healthcheck.py"]
CMD ["gunicorn", "--config", "gunicorn.conf.py", "config.wsgi:application"]
