# Local development

Three ways to run ShopFlow on your machine. Start with **A**; move to **B** when you work on
Celery, locking or anything PostgreSQL-specific; use **C** to try the production image.

| Mode | Database | Background tasks | Settings | Good for |
| --- | --- | --- | --- | --- |
| **A. Quick** | SQLite | in-process (`CELERY_TASK_ALWAYS_EAGER=true`) | development | API, models, dashboard, most features |
| **B. Full** | PostgreSQL | Redis + Celery worker + Beat | development | webhooks end to end, retries, sweeper, scheduled jobs, `SKIP LOCKED` |
| **C. Docker** | PostgreSQL container | Redis + worker + Beat containers | **production** | checking the image, gunicorn, health checks, release step |

Requirements: Python 3.11+ (CI and the image use 3.13), Node.js 18+ for the dashboard,
optionally Docker, Redis 7 and PostgreSQL 16.

---

## A. Quick start (SQLite, no Redis, no Shopify)

```bash
git clone https://github.com/numa-alset/shopflow-BIOMedical.git
cd shopflow-BIOMedical
git checkout staging

python -m venv .venv
source .venv/bin/activate              # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install ruff                       # lint, same as CI

cp .env.development .env               # Windows: copy .env.development .env

python manage.py migrate
python manage.py seed_demo_data --username demo --password 'Demo-pass-123'
python manage.py createsuperuser       # for /admin/
python manage.py runserver
```

Check it:

```bash
curl http://127.0.0.1:8000/healthz     # {"status": "ok"}
curl http://127.0.0.1:8000/readyz      # {"status": "ok", "detail": "ok"}
```

Dashboard, in a second terminal:

```bash
cd frontend
npm install
npm run dev                            # http://localhost:5173, proxies /api to :8000
```

Sign in as `demo` / `Demo-pass-123`. You see the four sample products, one of them low on stock.
Point the dashboard at another backend with `BACKEND_URL=http://host:port npm run dev`.

Admin: http://127.0.0.1:8000/admin/ with your superuser. Useful pages: Shops, Shop memberships,
Shopify webhook events (status filter, replay action), Inventory movements, Inventory alerts,
Reconciliation runs, Audit log.

API docs: http://127.0.0.1:8000/api/docs/ (Swagger UI). Click **Authorize** and paste
`Bearer <access token>` from `POST /api/auth/login/`. Operator endpoints are under
`/api/manage/` ([management API guide](management-api.md)).

### Send a test webhook

`SHOPIFY_CLIENT_SECRET=whsec` in `.env.development` lets you sign webhooks yourself:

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
# → {"success": true, "received": true, "duplicate": false}
```

In mode A the event is processed during the request (eager). Send the same request again:
`"duplicate": true`, and still only one order. Change `X-Shopify-Webhook-Id` for a new delivery.

On Windows PowerShell, use Git Bash or WSL for this snippet, or compute the HMAC in Python:

```python
import base64, hashlib, hmac
body = b'{"id":9001, ...}'
print(base64.b64encode(hmac.new(b"whsec", body, hashlib.sha256).digest()).decode())
```

---

## B. Full stack (PostgreSQL + Redis + Celery)

### 1. Start PostgreSQL and Redis

With Docker (only these two services):

```bash
docker run -d --name shopflow-pg -p 5432:5432 \
  -e POSTGRES_DB=shopflow -e POSTGRES_USER=shopflow -e POSTGRES_PASSWORD=shopflow \
  postgres:16-alpine
docker run -d --name shopflow-redis -p 6379:6379 redis:7-alpine
```

Or natively (`brew install postgresql@16 redis`, `apt install postgresql redis-server`).

### 2. Switch `.env` to them

In `.env`, uncomment the `POSTGRES_*` block and set:

```dotenv
POSTGRES_DB=shopflow
POSTGRES_USER=shopflow
POSTGRES_PASSWORD=shopflow
POSTGRES_HOST=localhost
CELERY_TASK_ALWAYS_EAGER=false
CELERY_BROKER_URL=redis://localhost:6379/0
```

```bash
python manage.py migrate
python manage.py seed_demo_data --username demo --password 'Demo-pass-123'
```

### 3. Run four processes (four terminals)

```bash
python manage.py runserver                                               # 1. web
celery -A config worker -l info -Q default,webhooks,sync,notifications   # 2. worker
celery -A config beat -l info                                            # 3. exactly ONE beat
cd frontend && npm run dev                                               # 4. dashboard
```

Windows: add `--pool=solo` to the worker command.

Check the worker: `celery -A config inspect ping` → `1 node online`.

Send the test webhook from mode A. The receiver answers at once; the worker log shows
`Webhook event processed [... outcome=succeeded ...]` with the same `correlation_id` as the
receiver's `Shopify webhook stored` line.

### 4. Things worth trying in this mode

| Try | How | What you should see |
| --- | --- | --- |
| Redis outage | stop Redis, send a webhook, start Redis | receiver still answers 200; event stays `pending`; the sweeper processes it within ~60 s |
| Retry and dead letter | send `products/update` for a product while `SHOPIFY_CLIENT_ID` is empty | event goes `retry` (5 s, 10 s with the dev values), then `dead` after 3 attempts |
| Replay | `python manage.py replay_webhook_events --id <id>` or admin action | event back to `pending`, processed again, `webhook_event.replayed` in the audit log |
| Fallback worker | stop Celery, run `python manage.py process_shopify_webhooks --watch` | events are processed by the polling command |
| Nightly job now | `python manage.py reconcile_inventory --shop-id 1` (needs Shopify) | a `ReconciliationRun` row in the admin |

---

## C. Production-like stack (Docker Compose)

```bash
cp .env.docker.development .env
docker compose up --build
```

Compose starts `db` and `redis` → runs `migrate` once → starts `web` (gunicorn on
http://localhost:8000), `celery_worker` and one `celery_beat`. The image uses **production
settings**, so `.env.docker.development` turns off the HTTPS redirect for plain-HTTP localhost.

```bash
docker compose ps                                        # all healthy, migrate exited 0
curl http://localhost:8000/readyz
docker compose exec web python manage.py createsuperuser
docker compose exec web python manage.py seed_demo_data --username demo --password 'Demo-pass-123'
docker compose logs -f celery_worker                     # JSON log lines
docker compose exec celery_worker celery -A config inspect ping
docker compose down                                      # add -v to drop the database volume
```

Run the dashboard against it with `cd frontend && npm run dev` (it proxies to port 8000).

Switch back to mode A/B afterwards with `cp .env.development .env`.

---

## Connecting a real Shopify development store

ADR 0001: ShopFlow connects stores **in our own organization** with the client-credentials
grant. No OAuth install flow.

1. In the Shopify Dev Dashboard / Partner Dashboard, create (or open) the custom app, give it
   Admin API scopes `read_products`, `read_inventory`, `read_orders`, and install it on your
   development store.
2. Put the app's **Client ID** and **Client secret** in `.env` (`SHOPIFY_CLIENT_ID`,
   `SHOPIFY_CLIENT_SECRET`). The secret also verifies webhook HMACs, so the `whsec` demo
   signature stops working.
3. Expose your local server over HTTPS so Shopify can deliver webhooks:

   ```bash
   ngrok http 8000
   ```

   Set `SHOPIFY_WEBHOOK_BASE_URL=https://<id>.ngrok-free.app` and add that host to
   `DJANGO_ALLOWED_HOSTS`. Restart runserver.
4. In `/admin/` create a **Shop** (domain `your-store` or `your-store.myshopify.com`) and a
   **Shop membership** with you as `owner`.
5. In the dashboard's Settings page click **Test connection**. On the first success ShopFlow
   creates the webhook subscriptions (products, inventory, orders, `app/uninstalled`).
6. Import the catalog and orders, and check the subscriptions:

   ```bash
   python manage.py sync_shopify_products --shop-id 1
   python manage.py sync_shopify_orders --shop-id 1
   python manage.py sync_webhook_subscriptions --shop-id 1     # repair / verify
   python manage.py refresh_stock_alerts --shop-id 1           # open alerts for already-low variants
   ```

7. Change a product or its stock in Shopify, or place a test order: the event appears in
   the admin, then the change appears in the dashboard.

A free ngrok URL changes on every restart. Run `sync_webhook_subscriptions --shop-id 1` after
you change `SHOPIFY_WEBHOOK_BASE_URL`; it fixes the callback URLs in place.

---

## Management commands

| Command | What it does |
| --- | --- |
| `seed_demo_data --username U --password P` | demo shop, user, the assignment's four products (offline, idempotent) |
| `sync_shopify_products --shop-id N` | full catalog import (audited as `catalog.sync`) |
| `sync_shopify_orders --shop-id N` | full order import (audited as `orders.sync`) |
| `sync_webhook_subscriptions --shop-id N \| --all` | create missing, fix wrong URLs, delete stale subscriptions |
| `register_shopify_webhooks` | deprecated alias of the above |
| `process_shopify_webhooks [--watch]` | polling fallback worker when Celery is down |
| `replay_webhook_events --id N \| --all-dead [--topic T] [--shop-domain D] [--dry-run]` | dead → pending |
| `reconcile_inventory --shop-id N \| --all` | compare stock with Shopify and fix drift (audited) |
| `refresh_stock_alerts --shop-id N \| --all` | open alerts for variants already low |
| `apply_customer_data_retention [--days N] [--dry-run]` | GDPR retention (run daily) |
| `sentry_test` | send a test error to Sentry |

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `ImproperlyConfigured: Could not decrypt a stored Shopify access token` | `SHOPIFY_TOKEN_ENCRYPTION_KEY` changed | restore the old key, or clear the token in the admin and test the connection again |
| Webhook answers `401` | HMAC signed with a different secret than `SHOPIFY_CLIENT_SECRET` | sign with the same secret; in real mode Shopify signs with the app secret |
| Webhook answers `404` | no **active** shop with that domain | create the shop / set `is_active`, domain must match `X-Shopify-Shop-Domain` |
| Dashboard shows 401 everywhere | not signed in, or token expired twice | sign in again |
| `Specify shop_id when you belong to multiple active shops` | user is in several shops | pick a shop in the dashboard, or add `?shop_id=` |
| Events stay `pending` | `CELERY_TASK_ALWAYS_EAGER=false` but no worker / Redis | start Redis and the worker, or set eager to `true` |
| Scheduled jobs never run | no Beat running (eager mode has no Beat) | run `celery -A config beat` (exactly one) |
| `429 Too Many Requests` on login | login throttle | wait a minute; dev values in `.env.development` are generous |
| `DisallowedHost` with ngrok | host missing from `DJANGO_ALLOWED_HOSTS` | add the ngrok host |
