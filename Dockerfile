# syntax=docker/dockerfile:1
# ShopFlow backend image (V2-27): web (gunicorn), Celery worker and Beat share it.

FROM python:3.13-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /build
COPY requirements.txt .
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --upgrade pip \
 && /opt/venv/bin/pip install -r requirements.txt


FROM python:3.13-slim AS runtime

# Commit SHA, used as the Sentry release (V2-28). Pass with --build-arg GIT_SHA=$(git rev-parse HEAD).
ARG GIT_SHA=""
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DJANGO_SETTINGS_MODULE=config.settings.production \
    GIT_SHA=${GIT_SHA}

RUN groupadd --system app && useradd --system --gid app --home-dir /app --shell /usr/sbin/nologin app
WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY --chown=app:app manage.py gunicorn.conf.py ./
COPY --chown=app:app config ./config
COPY --chown=app:app apps ./apps

# Collect static files at build time. The values below exist only for this step, so
# production settings can load; none of them are real or kept in the image.
RUN DJANGO_SECRET_KEY=build-only-not-a-real-secret-0123456789-abcdefghijklmnopqrstuvwxyz \
    SHOPIFY_TOKEN_ENCRYPTION_KEY=build-only \
    DJANGO_ALLOWED_HOSTS=localhost \
    POSTGRES_DB=build POSTGRES_USER=build POSTGRES_PASSWORD=build POSTGRES_HOST=localhost \
    python manage.py collectstatic --noinput \
 && chown -R app:app /app/staticfiles

USER app
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"

# Web by default. Other roles use the same image with another command:
#   worker: celery -A config worker -l info -Q default,webhooks,sync,notifications
#   beat:   celery -A config beat -l info --schedule=/tmp/celerybeat-schedule (exactly one)
# Migrations are a separate release step: python manage.py migrate --noinput
CMD ["gunicorn", "config.wsgi:application", "--config", "gunicorn.conf.py"]
