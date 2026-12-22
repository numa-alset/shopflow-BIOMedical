# ShopFlow BIOMedical

[![CI](https://github.com/numa-alset/shopflow-BIOMedical/actions/workflows/ci.yml/badge.svg?branch=staging)](https://github.com/numa-alset/shopflow-BIOMedical/actions/workflows/ci.yml)

A small ERP backend that connects a Shopify store to an internal warehouse view.
Shopify is the source of truth for products and stock; the ERP adds what Shopify
doesn't have — **minimum stock per variant**, **low-stock detection**, and a
**reliable, duplicate-free order inbox** — and shows it in a React dashboard.

Built for the "Nordlicht Supply" backend assignment and extended in V2 with
multi-shop support, hardened security, and encrypted per-shop credentials.

- **Documentation index: [`docs/README.md`](docs/README.md)** — local setup, testing, deployment, configuration, architecture + UML, one page per V2 task
- Architecture and design decisions: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- V2 progress, review findings, and roadmap: [`docs/V2_ROADMAP.md`](docs/V2_ROADMAP.md)
- Change history: [`CHANGELOG.md`](CHANGELOG.md)

## Features

- Shopify product, variant, and inventory sync (GraphQL Admin API, paginated)
- ERP-managed minimum stock and stock status: `normal`, `low_stock`, `out_of_stock`, `not_configured`
- Shopify webhooks: HMAC-verified, stored first, processed by a worker, deduplicated by webhook ID
- Order import with line-item snapshots; one order per Shopify order ID per shop
- Multi-shop: every product, variant, order, and webhook event belongs to a shop; owner/admin/staff roles
- Encrypted per-shop access tokens, connection health check, and disconnect
- JWT-authenticated REST API with pagination, search, ordering, and throttling
- React + TypeScript dashboard with login and shop switching
- Offline demo mode: `seed_demo_data` loads the assignment's sample products

## Requirements

- Python 3.11+
- Node.js 18+ (dashboard only)
- Shopify custom app credentials (optional — not needed for the demo)

## Quick start (demo, no Shopify needed)

```bash
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
cp .env.development .env             # Windows: copy .env.development .env

python manage.py migrate
python manage.py seed_demo_data --username demo --password 'Demo-pass-123'
python manage.py runserver
```

In a second terminal:

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:5173 and sign in as `demo`. You will see the four sample
products from the assignment:

| SKU | Stock | Minimum | Status |
| --- | ---: | ---: | --- |
| NL-ZELT-2P | 18 | 15 | normal |
| NL-LAMPE-01 | 40 | 20 | normal |
| NL-FLASCHE-75 | 3 | 50 | **low_stock** |
| NL-KOCHER-X | 8 | — | not_configured |

### Simulating a Shopify order

With `SHOPIFY_CLIENT_SECRET=whsec` in `.env`:

```bash
BODY='{"id":9001,"email":"kunde@example.com","currency":"EUR","total_price":"59.70","line_items":[{"variant_id":2003,"sku":"NL-FLASCHE-75","title":"Trinkflasche 750 ml","quantity":3,"price":"19.90"}]}'
SIG=$(printf '%s' "$BODY" | openssl dgst -sha256 -hmac whsec -binary | base64)

curl -X POST http://127.0.0.1:8000/api/shopify/webhooks/ \
  -H 'Content-Type: application/json' \
  -H "X-Shopify-Hmac-Sha256: $SIG" \
  -H 'X-Shopify-Topic: orders/create' \
  -H 'X-Shopify-Shop-Domain: nordlicht-supply.myshopify.com' \
  -H 'X-Shopify-Webhook-Id: demo-1' \
  -d "$BODY"

# .env.development processes it right away (CELERY_TASK_ALWAYS_EAGER=true).
# With Celery off and eager off, run: python manage.py process_shopify_webhooks
```

Send the same request again: the response says `"duplicate": true` and no second order is created.

## Configuration

Settings are split into `config/settings/{base,development,production}.py`.
`manage.py` defaults to development; `wsgi.py`/`asgi.py` default to production.
A local `.env` is loaded automatically. See [`.env.example`](.env.example).

| Variable | Dev default | Production |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | insecure dev key | **required** |
| `DJANGO_ALLOWED_HOSTS` | `127.0.0.1,localhost` | **required**, no `*` |
| `DJANGO_DEBUG` | `true` | always `false` |
| `SHOPIFY_TOKEN_ENCRYPTION_KEY` | dev-only key | **required** (separate from the secret key) |
| `SHOPIFY_CLIENT_ID` / `SHOPIFY_CLIENT_SECRET` | empty | required for Shopify calls and webhooks |
| `SHOPIFY_API_VERSION` | `2026-10` | `YYYY-MM` |
| `SHOPIFY_WEBHOOK_BASE_URL` | empty | public HTTPS URL |
| `POSTGRES_DB/USER/PASSWORD/HOST/PORT` | SQLite is used | **required** |
| `DJANGO_BEHIND_PROXY` | — | `true` if TLS ends at a load balancer |
| `DJANGO_NUM_PROXIES` | `0` | `1` when behind a proxy, else `0` (see below) |
| `DJANGO_THROTTLE_LOGIN` / `_TOKEN_REFRESH` | `10/min` / `30/min` | per client IP |
| `DJANGO_THROTTLE_ANON` / `_USER` | `100/hour` / `1000/hour` | |
| `DJANGO_SECURE_HSTS_PRELOAD` | — | `false` (opt-in) |
| `DJANGO_LOG_FORMAT` | `console` (dev), `json` (prod) | `json` for log collectors |
| `DJANGO_LOG_LEVEL` | `INFO` | |
| `WEB_CONCURRENCY` / `GUNICORN_TIMEOUT` | `≤4` / `60` | gunicorn workers / request timeout |
| `GUNICORN_FORWARDED_ALLOW_IPS` | `127.0.0.1` | your reverse proxy's address |
| `DJANGO_DB_CONN_MAX_AGE` | `60` | seconds to reuse DB connections |
| `CUSTOMER_DATA_RETENTION_DAYS` | `365` | customer data on orders/payloads removed after this (see `docs/PRIVACY.md`) |
| `PRIVACY_EXPORT_RETENTION_DAYS` | `30` | data-request exports cleared after this |
| `SENTRY_DSN` | — (Sentry off) | your project DSN; verify with `python manage.py sentry_test` |
| `SENTRY_ENVIRONMENT` | `development` / `production` | |
| `SENTRY_RELEASE` (or `GIT_SHA`) | — | commit SHA, set at build time |
| `SENTRY_TRACES_SAMPLE_RATE` | `0` (no tracing) | e.g. `0.1` once tracing is wanted (V2-21) |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | — | admin origin(s) |

Production settings refuse to start if a required value is missing.

### Rate limiting and proxies

Login and token refresh are limited per client IP. Django only sees the real
client IP if it knows how many of **your own** proxies are in front of it:

- `DJANGO_NUM_PROXIES=0`: the client IP is `REMOTE_ADDR`, and `X-Forwarded-For`
  is ignored, because clients can set it to anything.
- `DJANGO_NUM_PROXIES=N`: the client IP is the address `N` hops back in
  `X-Forwarded-For`. Set this to the real number of proxies. If it's too low,
  everyone shares one bucket; if it's too high, clients can forge their IP.

Throttle counters live in the Django cache. The default cache is per process, so
with several gunicorn workers the limits apply per worker until a shared cache
(Redis, V2-14) is configured.

## Connecting a real Shopify store

1. Create a custom app in Shopify with Admin API scopes `read_products`, `read_inventory`, `read_orders`.
2. Set `SHOPIFY_CLIENT_ID` and `SHOPIFY_CLIENT_SECRET`.
3. In Django admin (`/admin/`), create a **Shop** (domain `your-store` or `your-store.myshopify.com`) and add yourself as **owner**.
4. Run, using that shop's ID:

```bash
python manage.py sync_shopify_products --shop-id 1
python manage.py sync_shopify_orders --shop-id 1
python manage.py sync_webhook_subscriptions --shop-id 1  # needs SHOPIFY_WEBHOOK_BASE_URL
python manage.py process_shopify_webhooks --watch
```

The dashboard's Settings page has **Test connection**, which also records the shop's health
(`connected` / `error` + last error). The first successful test also creates the shop's
webhook subscriptions, so the `sync_webhook_subscriptions` step is only needed to repair them.

## API

All endpoints except login, token refresh, and the webhook require `Authorization: Bearer <access>`.
Shop-scoped endpoints use the user's only shop, or `?shop_id=<id>` when they belong to several.
List endpoints are paginated (`?page=`, `?page_size=` up to 200) and support `?search=` and `?ordering=`.

| Method | Endpoint | Who |
| --- | --- | --- |
| `POST` | `/api/auth/login/` · `/api/auth/token/refresh/` | public (throttled) |
| `POST` | `/api/auth/register/` | Django staff |
| `GET` | `/api/shops/` | authenticated |
| `GET` | `/api/products/` · `/api/products/{id}/` | shop member (read-only) |
| `GET` | `/api/products/variants/` · `low-stock/` · `out-of-stock/` | shop member |
| `PATCH` | `/api/products/variants/{id}/minimum-stock/` | owner / admin |
| `GET` | `/api/orders/` | shop member |
| `POST` | `/api/shopify/test-connection/` · `/api/shopify/disconnect/` | owner / admin |
| `POST` | `/api/shopify/webhooks/` | Shopify (HMAC) |

Products and orders are read-only on purpose: they are created and edited in Shopify.

## Tests

```bash
python manage.py test
```

573 tests cover stock-status rules, sync mapping and validation, order idempotency,
webhook HMAC and deduplication, tenant isolation, permissions, credential encryption,
and production settings guards. Shopify is mocked at the HTTP boundary. Live tests
against a development store run only when `RUN_SHOPIFY_INTEGRATION_TESTS=1`.

Tests use SQLite by default. To run them against PostgreSQL like CI does, set
`POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` (and `POSTGRES_HOST`) first.

```bash
ruff check .                                   # lint
python manage.py makemigrations --check        # no missing migrations
pip-audit -r requirements.txt                  # known vulnerabilities
```

### CI

GitHub Actions (`.github/workflows/ci.yml`) runs on every pull request and on pushes to
`staging` and `main`: ruff, system checks, missing-migration check, migrations on an
empty PostgreSQL 16 database, the test suite, `check --deploy` with production
settings, and `pip-audit`. Dependabot opens weekly dependency PRs against `staging`.

## Project structure

```text
apps/
  accounts/   JWT login, admin-only registration
  shops/      Shop, ShopMembership, roles, encrypted token field, connection service
  products/   Product, ProductVariant, stock status, selectors, minimum-stock service
  orders/     Order, OrderItem (with SKU/title/price snapshots)
  shopify/    API client, sync services, webhook receiver/handlers, management commands
  audit/      append-only audit trail of sensitive actions (V2-20)
  inventory/  stock movement history and the single stock writer
  events/ notifications/   placeholders for planned V2 work
config/       settings (base/development/production), urls, pagination
frontend/     React + Vite dashboard
docs/         architecture, UML, guides, per-task docs, runbooks (start at docs/README.md)
```

## Docker

```bash
cp .env.docker.development .env   # local values; for a server start from .env.example
docker compose up --build # db + redis → migrate (once) → web (gunicorn :8000),
                          # celery_worker (webhooks + scheduled jobs) and celery_beat
```

Health checks: `/healthz` (process up) and `/readyz` (database reachable, migrations applied).
See [`docs/runbooks/deploy.md`](docs/runbooks/deploy.md) for building, releasing and rolling back.

## Background tasks (Celery)

Webhook processing and scheduled jobs (nightly inventory reconciliation, daily webhook
subscription sync, the webhook sweeper) run on Celery with Redis as the broker. The receiver saves
each event and sends a message after commit; a worker processes it within about a second. Docker Compose starts everything. Without Docker:

```bash
redis-server                                   # or: docker run -p 6379:6379 redis:7-alpine
celery -A config worker -l info -Q default,webhooks,sync,notifications
celery -A config beat -l info                  # exactly ONE beat process
celery -A config inspect ping                  # health check: every worker answers "pong"
```

On Windows add `--pool=solo` to the worker. `CELERY_TASK_ALWAYS_EAGER=true` runs tasks inside
the calling process without Redis: development only (production refuses it). Tests always run
eagerly, so they need no Redis.

Without Celery, `python manage.py process_shopify_webhooks --watch` still processes webhooks (fallback).

## Known limitations

See [`docs/V2_ROADMAP.md`](docs/V2_ROADMAP.md#known-limitations).
