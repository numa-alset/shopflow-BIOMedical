# Testing

How to check the backend locally the same way CI does, plus manual end-to-end checks.

## 1. The automated suite

```bash
source .venv/bin/activate
python manage.py test                     # 573 tests, ~25 s on SQLite
```

- Settings: `config.settings.development`. `manage.py test` turns on
  `CELERY_TASK_ALWAYS_EAGER` and `CELERY_TASK_EAGER_PROPAGATES`, so **no Redis is needed** and a
  failing task fails the test.
- Shopify is mocked at the HTTP boundary (`ShopifyClient` / injected fakes). No network.
- Skipped by default: the PostgreSQL-only `SKIP LOCKED` test and the live Shopify tests.

### Run against PostgreSQL (like CI)

Row locking (`SELECT … FOR UPDATE SKIP LOCKED`) only really runs on PostgreSQL.

```bash
docker run -d --name shopflow-pg -p 5432:5432 \
  -e POSTGRES_DB=shopflow -e POSTGRES_USER=shopflow -e POSTGRES_PASSWORD=shopflow postgres:16-alpine

POSTGRES_DB=shopflow POSTGRES_USER=shopflow POSTGRES_PASSWORD=shopflow POSTGRES_HOST=localhost \
  python manage.py test --noinput
```

The test runner creates and drops `test_shopflow`; the user needs `CREATEDB`.

### Run one app, class or test

```bash
python manage.py test apps.shopify.tests.test_webhook_retry
python manage.py test apps.inventory.test_alerts.LifecycleTests
python manage.py test apps.shopify.tests.test_async_dispatch -v 2
python manage.py test --parallel auto                 # faster on many cores
python manage.py test --failfast
```

### Live Shopify integration tests (optional)

Against a real development store, with real `SHOPIFY_CLIENT_ID` / `SHOPIFY_CLIENT_SECRET`:

```bash
RUN_SHOPIFY_INTEGRATION_TESTS=1 SHOPIFY_TEST_SHOP_DOMAIN=your-dev-store.myshopify.com \
  python manage.py test apps.shopify.tests.test_shopify_integration
```

## 2. Where the tests are

| Area | Tests |
| --- | --- |
| Settings, security, throttling | `apps/accounts/tests.py`, `apps/shops/tests.py` (production guards, `NUM_PROXIES`) |
| Tenant isolation, roles | `apps/shopify/tests/test_shop_isolation.py`, `apps/shops/tests.py`, `apps/products/tests.py`, `apps/orders/tests.py` |
| Credentials, encryption | `apps/shopify/tests/test_shop_credentials.py` |
| Webhook receiver, HMAC | `test_webhook_receiver.py`, `test_webhook_security.py` |
| Event state machine | `test_webhook_event_state.py` |
| Idempotency, claiming, concurrency | `test_webhook_idempotency.py` (incl. two-connection PostgreSQL test) |
| Retries, dead letters, replay | `test_webhook_retry.py` |
| Async dispatch, sweeper | `test_async_dispatch.py`, `test_tasks.py`, `apps/common/test_celery.py` |
| Shopify client resilience | `test_client_resilience.py` |
| Products create/update/delete | `test_product_handlers.py`, `test_product_deletion.py`, `test_product_sync.py` |
| Inventory | `test_inventory_sync.py`, `apps/inventory/tests.py`, `apps/inventory/test_alerts.py` |
| Reconciliation | `test_reconciliation.py` |
| Webhook subscriptions | `test_webhook_subscriptions.py` |
| Orders | `test_order_sync.py`, `test_order_lifecycle.py`, `apps/orders/tests.py` |
| Privacy (GDPR) | `test_privacy.py` |
| Audit trail | `apps/audit/tests.py` |
| Logging, Sentry, health | `apps/common/tests.py`, `test_sentry.py`, `test_health.py` |

Tests that use the PostgreSQL-specific path are guarded with
`@unittest.skipUnless(connection.vendor == "postgresql", ...)`.

## 3. The other CI checks

Run these before you open a PR; CI runs all of them (`.github/workflows/ci.yml`).

```bash
ruff check .                                         # lint (print() is forbidden: rule T20)
ruff check . --fix                                   # auto-fix imports etc.
python manage.py check                               # Django system checks
python manage.py makemigrations --check --dry-run    # no model change without a migration
pip install pip-audit && pip-audit -r requirements.txt

# production settings check (dummy values, never used to connect)
DJANGO_SETTINGS_MODULE=config.settings.production \
DJANGO_SECRET_KEY=ci-only-production-check-key-that-is-long-enough-for-django-checks-0123456789 \
SHOPIFY_TOKEN_ENCRYPTION_KEY=ci-only DJANGO_ALLOWED_HOSTS=api.example.com \
POSTGRES_DB=x POSTGRES_USER=x POSTGRES_PASSWORD=x POSTGRES_HOST=x \
python manage.py check --deploy --fail-level WARNING
```

Docker image smoke test (what the CI `docker` job does):

```bash
docker build --build-arg GIT_SHA=$(git rev-parse HEAD) -t shopflow-backend:local .
docker run -d --name web -p 8000:8000 --env-file ci.env shopflow-backend:local
curl -fsS http://127.0.0.1:8000/healthz
test "$(docker exec web id -u)" != "0"     # runs as non-root
docker rm -f web
```

(`ci.env` holds the same dummy production values as above; see the workflow.)

## 4. Manual end-to-end checks

Use [local development mode B](local-development.md#b-full-stack-postgresql--redis--celery)
(PostgreSQL + Redis + worker + Beat) and `SHOPIFY_CLIENT_SECRET=whsec`.

A small helper keeps the commands short:

```bash
send() {  # send <topic> <webhook-id> '<json body>'
  local sig; sig=$(printf '%s' "$3" | openssl dgst -sha256 -hmac whsec -binary | base64)
  curl -s -X POST http://127.0.0.1:8000/api/shopify/webhooks/ \
    -H 'Content-Type: application/json' -H "X-Shopify-Hmac-Sha256: $sig" \
    -H "X-Shopify-Topic: $1" -H 'X-Shopify-Shop-Domain: nordlicht-supply.myshopify.com' \
    -H "X-Shopify-Webhook-Id: $2" -d "$3"; echo
}
```

| # | Scenario | Steps | Expected |
| --- | --- | --- | --- |
| 1 | Order import | `send orders/create o-1 '{"id":9001,"email":"k@example.com","currency":"EUR","total_price":"19.90","line_items":[{"variant_id":2003,"sku":"NL-FLASCHE-75","title":"Trinkflasche","quantity":1,"price":"19.90"}]}'` | `duplicate:false`; event `succeeded`; order in `/api/orders/` |
| 2 | Duplicate delivery | repeat #1 with the same ID `o-1` | `duplicate:true`; still one order; no second Celery message |
| 3 | Bad signature | change one character of the body after signing | `401`, nothing stored |
| 4 | Unknown shop | `X-Shopify-Shop-Domain: other.myshopify.com` | `404` |
| 5 | Retry → dead | `send products/update p-1 '{"id":1001,"admin_graphql_api_id":"gid://shopify/Product/1001","updated_at":"2030-01-01T00:00:00Z"}'` with `SHOPIFY_CLIENT_ID` empty | `retry` (attempt 1) → `dead` after `SHOPIFY_WEBHOOK_MAX_ATTEMPTS` with "Shopify credentials are missing" |
| 6 | Replay | `python manage.py replay_webhook_events --id <id>` | back to `pending`/`retry`; `webhook_event.replayed` in the audit log |
| 7 | Invalid payload | `send orders/create o-bad '{"id":null}'` | `dead` at once (not retried) |
| 8 | Redis outage | `docker stop shopflow-redis`; `send orders/create o-2 ...`; `docker start shopflow-redis` | 200 in < 0.5 s; event `pending`; processed by the sweeper within ~60 s |
| 9 | Worker crash | stop the worker while an event is `processing` (use a breakpoint) | reclaimed after `SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS` |
| 10 | Low-stock alert | `PATCH /api/products/variants/<id>/minimum-stock/ {"minimum_stock": 50}` for a variant with stock 3 | active `low_stock` alert; `variant.minimum_stock_changed` audit entry |
| 11 | Alert resolution | set `minimum_stock` to `null` | alert `resolved` |
| 12 | Throttle | 11 wrong logins within a minute from one IP (with the default `10/min`) | `429` |
| 13 | Tenant isolation | user of shop A calls `/api/products/variants/?shop_id=<B>` | `403` |
| 14 | Health | `curl /healthz`, stop PostgreSQL, `curl /readyz` | `200`; then `503` with the reason |

Getting a JWT for the API calls:

```bash
ACCESS=$(curl -s -X POST http://127.0.0.1:8000/api/auth/login/ -H 'Content-Type: application/json' \
  -d '{"username":"demo","password":"Demo-pass-123"}' | python -c 'import json,sys;print(json.load(sys.stdin)["access"])')
curl -s -H "Authorization: Bearer $ACCESS" 'http://127.0.0.1:8000/api/products/variants/?page_size=50'
```

## 5. Writing new tests

- Mock Shopify at the client: pass a fake client/product source into the service, or patch
  `ShopifyClient` methods. Never call the real API in the default suite.
- Webhook flows: create a `ShopifyWebhookEvent`, then call `run_claimed_event` / the task.
  Celery runs eagerly in tests, so `.delay()` executes in place.
- Anything that changes stock must go through `record_stock_change`; assert the
  `InventoryMovement` too.
- Anything sensitive must write an `AuditLog`; assert the action and that secrets are masked.
- Use `self.captureOnCommitCallbacks(execute=True)` when the code enqueues in `on_commit`.
- PostgreSQL-only behaviour: guard with `skipUnless(connection.vendor == "postgresql")`.
