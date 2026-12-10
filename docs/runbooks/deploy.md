# Runbook: deploy the backend

One image (`Dockerfile`) runs three roles:

| Role | Command | How many |
| --- | --- | --- |
| **release** | `python manage.py migrate --noinput` | once per deploy, **before** the new web/worker start |
| **web** | default `CMD`: gunicorn on port 8000 | 1+ behind a TLS-terminating proxy |
| **celery_worker** | `celery -A config worker -Q default,webhooks,sync,notifications` | 1+ (webhooks and scheduled jobs) |
| **celery_beat** | `celery -A config beat --schedule=/tmp/celerybeat-schedule` | **exactly 1** (two run every job twice) |

Workers and beat need Redis (`CELERY_BROKER_URL`). Restart them on every deploy: a running
worker keeps the old code. Check workers with `celery -A config inspect ping`.

## 1. Build

```bash
docker build --build-arg GIT_SHA=$(git rev-parse HEAD) -t shopflow-backend:$(git rev-parse --short HEAD) .
```

`GIT_SHA` becomes the Sentry release (V2-28). Static files are collected at build time and
served by WhiteNoise. The image runs as a non-root user. CI builds and smoke-tests the image
on every PR.

## 2. Configure

Copy `.env.example` and fill in at least:

- `DJANGO_SECRET_KEY`, `SHOPIFY_TOKEN_ENCRYPTION_KEY` (back this one up separately, see V2-30)
- `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`
- `POSTGRES_*`, `SHOPIFY_CLIENT_ID`, `SHOPIFY_CLIENT_SECRET`, `SHOPIFY_WEBHOOK_BASE_URL`
- Behind a proxy: `DJANGO_BEHIND_PROXY=true` (sets `NUM_PROXIES=1`), and
  `GUNICORN_FORWARDED_ALLOW_IPS` = the proxy's address
- Optional: `SENTRY_DSN`, `WEB_CONCURRENCY`, `GUNICORN_TIMEOUT`, `DJANGO_DB_CONN_MAX_AGE`

Production settings refuse to start if a required value is missing.

## 3. Release, then start

```bash
docker run --rm --env-file .env shopflow-backend:<sha> python manage.py migrate --noinput
# then roll out web and worker with the same image tag
```

Keep migrations backwards compatible with the version still running (add columns first,
remove them in a later release). The release step must finish before new pods/containers
take traffic.

## 4. Health checks

| Path | Meaning | Use for |
| --- | --- | --- |
| `/healthz` | process is up (no DB access) | liveness / container `HEALTHCHECK` |
| `/readyz` | DB reachable **and** all migrations applied; else `503` with the reason | readiness / load balancer target |

They work over plain HTTP from any host: they are answered before `ALLOWED_HOSTS` and the
HTTPS redirect, need no authentication, and are not request-logged.

## 5. Verify

1. `curl https://<host>/readyz` returns `{"status": "ok"}`.
2. `python manage.py sentry_test` (if Sentry is set): the event arrives with the new release.
3. Send a test webhook from Shopify; the logs show `Shopify webhook stored`, then
   `Webhook event processed` with the same `correlation_id`.
4. New host or changed `SHOPIFY_WEBHOOK_BASE_URL`: `python manage.py sync_webhook_subscriptions --all`.

## Local production-like stack

```bash
cp .env.example .env   # set POSTGRES_PASSWORD, DJANGO_SECRET_KEY, … (DJANGO_ALLOWED_HOSTS=localhost)
docker compose up --build
```

Compose runs `db` + `redis` → `migrate` (once) → `web`, `celery_worker` and `celery_beat`. The web service is on
`http://localhost:8000` (`/healthz`, `/readyz`, `/admin/`). Production settings redirect
plain HTTP to HTTPS. For a local HTTP-only run, set `DJANGO_SECURE_SSL_REDIRECT=false` in
`.env`. Never do this on a real deployment; `check --deploy` warns about it.

## Redis or Celery down

Webhooks are still accepted, verified and saved: the receiver never waits for Redis
(`retry=False`), so Shopify keeps getting `200`. Events wait as `pending`.

1. Bring Redis / the workers back. The sweeper (every 60 s) sends a message for every waiting
   event, up to 500 per run, so the backlog drains on its own.
2. If Celery stays down for long, run the fallback by hand with the same image:
   `python manage.py process_shopify_webhooks --watch`. It claims events the same way as the
   Celery task, so it is safe next to workers that come back.
3. Check: `celery -A config inspect ping`, and the admin's webhook events filtered by
   `pending` / `retry` going down.

## Rollback

Deploy the previous image tag. If the release added a migration, roll back the code only
when that migration is backwards compatible. Otherwise run
`python manage.py migrate <app> <previous_migration>` first.
