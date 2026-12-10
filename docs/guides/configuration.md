# Configuration reference

Every environment variable the backend reads, with its default in development and what
production needs. Settings live in `config/settings/{base,development,production}.py` and
`gunicorn.conf.py`. A `.env` file in the project root is loaded automatically.

Templates:

| File | Use |
| --- | --- |
| [`.env.development`](../../.env.development) | local run with `manage.py` (mode A/B) — `cp .env.development .env` |
| [`.env.docker.development`](../../.env.docker.development) | local `docker compose up` with production settings — `cp .env.docker.development .env` |
| [`.env.example`](../../.env.example) | starting point for staging / production |

**Required** = production refuses to start without it.

## Django core

| Variable | Dev default | Production | Notes |
| --- | --- | --- | --- |
| `DJANGO_SETTINGS_MODULE` | `config.settings.development` (`manage.py`, `celery`) | `config.settings.production` (image, `wsgi.py`, `asgi.py`) | |
| `DJANGO_SECRET_KEY` | insecure dev key | **required** | rotating it logs everyone out |
| `DJANGO_DEBUG` | `true` | always `false` | ignored in production |
| `DJANGO_ALLOWED_HOSTS` | `127.0.0.1,localhost` | **required**, explicit hosts, no `*` | comma-separated |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | — | your admin origin(s), e.g. `https://erp.example.com` | needed for `/admin/` behind HTTPS |
| `DJANGO_SECURE_SSL_REDIRECT` | — | `true` | `false` only for local HTTP docker compose |
| `DJANGO_SECURE_HSTS_SECONDS` | — | `31536000` | |
| `DJANGO_SECURE_HSTS_PRELOAD` | — | `false` | opt-in, hard to undo |
| `DJANGO_BEHIND_PROXY` | — | `true` behind a TLS-terminating proxy | trusts `X-Forwarded-Proto`; `NUM_PROXIES` defaults to 1 |
| `DJANGO_NUM_PROXIES` | `0` | number of your own proxies | 0 = ignore `X-Forwarded-For`. Too low: one shared throttle bucket; too high: spoofable |
| `DJANGO_DB_CONN_MAX_AGE` | — | `60` | seconds to reuse DB connections |

## Database

| Variable | Dev default | Production |
| --- | --- | --- |
| `POSTGRES_DB` | empty → SQLite `db.sqlite3` | **required** |
| `POSTGRES_USER` | — | **required** |
| `POSTGRES_PASSWORD` | — | **required** |
| `POSTGRES_HOST` | `localhost` | **required** (`db` in compose, set automatically) |
| `POSTGRES_PORT` | `5432` | `5432` |

## API throttling

| Variable | Default | Scope |
| --- | --- | --- |
| `DJANGO_THROTTLE_LOGIN` | `10/min` | per client IP, `/api/auth/login/` |
| `DJANGO_THROTTLE_TOKEN_REFRESH` | `30/min` | per client IP, `/api/auth/token/refresh/` |
| `DJANGO_THROTTLE_ANON` | `100/hour` | anonymous requests |
| `DJANGO_THROTTLE_USER` | `1000/hour` | authenticated requests |

Counters live in the Django cache, which is per process by default (limits apply per gunicorn
worker until a shared cache is configured).

JWT lifetimes are fixed in `base.py`: access 60 minutes, refresh 7 days.

## Shopify

| Variable | Default | Production | Notes |
| --- | --- | --- | --- |
| `SHOPIFY_CLIENT_ID` | empty | required for any Shopify call | custom app client ID |
| `SHOPIFY_CLIENT_SECRET` | empty | required | token requests **and** webhook HMAC verification |
| `SHOPIFY_API_VERSION` | `2026-10` | `YYYY-MM` | |
| `SHOPIFY_TOKEN_ENCRYPTION_KEY` | dev-only key | **required** | Fernet key derived via SHA-256; changing it makes stored tokens unreadable |
| `SHOPIFY_WEBHOOK_BASE_URL` | empty | `https://<public host>` | must be HTTPS; `/api/shopify/webhooks/` is appended |
| `SHOPIFY_HTTP_CONNECT_TIMEOUT_SECONDS` | `5` | | |
| `SHOPIFY_HTTP_READ_TIMEOUT_SECONDS` | `30` | | |
| `SHOPIFY_HTTP_MAX_RETRIES` | `3` | | in-call retries for timeouts, 429, 5xx |
| `SHOPIFY_HTTP_MAX_RETRY_WAIT_SECONDS` | `10` | | longer waits are left to the event backoff |
| `SHOPIFY_WEBHOOK_MAX_ATTEMPTS` | `5` | | then `dead` |
| `SHOPIFY_WEBHOOK_RETRY_BASE_SECONDS` | `30` | | backoff `base × 2^(n-1)` with jitter |
| `SHOPIFY_WEBHOOK_RETRY_MAX_SECONDS` | `3600` | | cap; must stay **below** `CELERY_BROKER_VISIBILITY_TIMEOUT` |
| `SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS` | `600` | | lease before a stuck event is reclaimed; must stay **above** `CELERY_TASK_TIME_LIMIT` |

## Reconciliation

| Variable | Default | Meaning |
| --- | --- | --- |
| `RECONCILIATION_ALERT_FIX_THRESHOLD` | `25` | a run that fixes this many variants gets `attention_reason` |
| `RECONCILIATION_ALERT_FAILURE_STREAK` | `3` | this many failed runs in a row get `attention_reason` |
| `RECONCILIATION_RUN_LOCK_SECONDS` | `1800` | a running run younger than this blocks "run now" in the management API |

## Celery

| Variable | Default | Notes |
| --- | --- | --- |
| `CELERY_BROKER_URL` | `redis://localhost:6379/0` | compose sets `redis://redis:6379/0` |
| `CELERY_TASK_ALWAYS_EAGER` | `false` | `true` = run tasks in-process, no Redis (development only; production refuses it). Tests force it on |
| `CELERY_TASK_SOFT_TIME_LIMIT` | `240` | |
| `CELERY_TASK_TIME_LIMIT` | `300` | must stay below the webhook processing lease (600) |
| `CELERY_BROKER_VISIBILITY_TIMEOUT` | `7200` | must stay above the longest retry delay (3600) |
| `CELERY_WORKER_CONCURRENCY` | `4` | compose only: parallel tasks per worker container |

A test (`apps/common/test_celery.py`) fails if the two "must stay" rules are broken.

## Logging

| Variable | Dev default | Production default |
| --- | --- | --- |
| `DJANGO_LOG_FORMAT` | `console` | `json` |
| `DJANGO_LOG_LEVEL` | `INFO` | `INFO` |

## Privacy (GDPR)

| Variable | Default | Meaning |
| --- | --- | --- |
| `CUSTOMER_DATA_RETENTION_DAYS` | `365` | orders and stored order payloads older than this are anonymised by `apply_customer_data_retention` |
| `PRIVACY_EXPORT_RETENTION_DAYS` | `30` | data-request exports are cleared after this |

## Notifications (V2-18)

| Variable | Default | Notes |
| --- | --- | --- |
| `SLACK_WEBHOOK_URL` | empty | Slack incoming webhook, must be `https://`. Secret |
| `SLACK_BOT_TOKEN` | empty | bot token (`xoxb-…`); wins over the webhook. Secret |
| `SLACK_CHANNEL` | empty | channel for the bot token, e.g. `#shopflow-alerts` |
| `NOTIFICATION_EMAIL_MIN_SEVERITY` | `warning` | `info`, `warning` or `critical`; per-shop overrides in `NotificationRoute` |
| `NOTIFICATION_MAX_ATTEMPTS` | `5` | then `failed` |
| `NOTIFICATION_RETRY_BASE_SECONDS` | `60` | backoff `base × 2^(n-1)` with jitter |
| `NOTIFICATION_RETRY_MAX_SECONDS` | `3600` | must stay below `CELERY_BROKER_VISIBILITY_TIMEOUT` |
| `NOTIFICATION_SEND_LEASE_SECONDS` | `300` | a claimed message whose worker died is retried after this |
| `NOTIFICATION_HTTP_CONNECT_TIMEOUT_SECONDS` / `_READ_TIMEOUT_SECONDS` | `5` / `10` | Slack HTTP |

No Slack variable set = no Slack messages (no rows are created for Slack).

## E-mail

| Variable | Dev default | Production default |
| --- | --- | --- |
| `DJANGO_EMAIL_BACKEND` | `django.core.mail.backends.console.EmailBackend` | `django.core.mail.backends.smtp.EmailBackend` |
| `EMAIL_HOST` / `EMAIL_PORT` | `localhost` / `587` | your SMTP server |
| `EMAIL_HOST_USER` / `EMAIL_HOST_PASSWORD` | empty | SMTP login (password is a secret) |
| `EMAIL_USE_TLS` / `EMAIL_USE_SSL` | `true` / `false` | |
| `EMAIL_TIMEOUT` | `10` | seconds |
| `DEFAULT_FROM_EMAIL` | `ShopFlow <shopflow@localhost>` | e.g. `ShopFlow <alerts@example.com>` |

## Metrics and tracing (V2-21)

| Variable | Default | Notes |
| --- | --- | --- |
| `METRICS_ENABLED` | `true` | `/metrics` on the web container |
| `METRICS_TOKEN` | empty | when set, `/metrics` needs `Authorization: Bearer <token>`; otherwise private/loopback clients only |
| `METRICS_INCLUDE_STATE` | `true` | event/notification counts and Celery queue depth at scrape time |
| `CELERY_METRICS_PORT` | `0` (off) | worker metrics port (compose: `9808`) |
| `PROMETHEUS_MULTIPROC_DIR` | empty | shared directory for multi-process metrics (compose: `/tmp/prometheus`) |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | empty | turns OpenTelemetry tracing on (OTLP/HTTP) |
| `OTEL_SERVICE_NAME` | `shopflow` | compose: `shopflow-web` / `shopflow-worker` |
| `SHOPFLOW_TRACING_CONSOLE` | — | `1` prints spans to the log (local debugging) |

## Sentry

| Variable | Default | Notes |
| --- | --- | --- |
| `SENTRY_DSN` | empty (off) | |
| `SENTRY_ENVIRONMENT` | `development` / `production` | |
| `SENTRY_RELEASE` | `GIT_SHA` | set by `docker build --build-arg GIT_SHA=…` |
| `SENTRY_TRACES_SAMPLE_RATE` | `0` | tracing off until V2-21 |
| `SENTRY_AGENT_HINTS` | — | `0` hides the sentry-sdk setup hint (read by the SDK) |

## gunicorn (web container)

| Variable | Default | Notes |
| --- | --- | --- |
| `WEB_CONCURRENCY` | `min(2 × CPU + 1, 4)` | worker processes |
| `GUNICORN_THREADS` | `1` | |
| `GUNICORN_TIMEOUT` | `60` | longest request before the worker is restarted |
| `GUNICORN_GRACEFUL_TIMEOUT` | `30` | |
| `GUNICORN_KEEPALIVE` | `5` | |
| `GUNICORN_MAX_REQUESTS` / `_JITTER` | `1000` / `100` | worker recycling |
| `GUNICORN_BIND` | `0.0.0.0:8000` | |
| `GUNICORN_FORWARDED_ALLOW_IPS` | `127.0.0.1` | proxy address(es) allowed to set `X-Forwarded-*` |
| `GUNICORN_LOG_LEVEL` | `info` | |
| `WEB_PORT` | `8000` | compose only: host port (`127.0.0.1:8000` to hide it behind a host proxy) |
| `GIT_SHA` | — | build arg, image tag in compose, Sentry release |

## Tests and frontend

| Variable | Where | Meaning |
| --- | --- | --- |
| `RUN_SHOPIFY_INTEGRATION_TESTS=1` | tests | run live tests against a development store |
| `SHOPIFY_TEST_SHOP_DOMAIN` | tests | the store for those tests |
| `BACKEND_URL` | `frontend/` dev server | where Vite proxies `/api` (default `http://127.0.0.1:8000`) |
| `VITE_API_BASE_URL` | `frontend/` build | API base URL (default `/api`, same origin) |

## Consistency rules at a glance

```text
CELERY_TASK_TIME_LIMIT (300)  <  SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS (600)
SHOPIFY_WEBHOOK_RETRY_MAX_SECONDS (3600)  <  CELERY_BROKER_VISIBILITY_TIMEOUT (7200)
SHOPIFY_TOKEN_ENCRYPTION_KEY  ≠  DJANGO_SECRET_KEY, and never changes without reconnecting shops
DJANGO_NUM_PROXIES  =  the real number of your proxies
exactly ONE celery beat process
```
