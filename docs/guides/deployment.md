# Deployment

How code gets from a feature branch to production, and how to stand up a new environment.
The short operational checklist (build → release → start → verify → rollback) is the
runbook [`../runbooks/deploy.md`](../runbooks/deploy.md); this guide explains the whole picture.

## 1. Environments and branches

| Environment | Branch | Settings | Purpose |
| --- | --- | --- | --- |
| Local | any | `config.settings.development` | development, [local guide](local-development.md) |
| CI | every PR, `staging`, `main` | development (tests) + production (`check --deploy`) | gate for merges |
| Staging | `staging` | `config.settings.production` | test V2 work with a Shopify development store |
| Production | `main` / `prod` | `config.settings.production` | real stores |

```mermaid
flowchart LR
    f["feature/V2-xx-…"] -->|"PR + green CI"| s["staging"]
    h["hotfix/main-…"] -->|"PR"| m["main"]
    s -->|"release PR<br/>after testing"| m
    m -->|"tag / fast-forward"| p["prod"]
    s -.->|"deploy"| se["staging env"]
    p -.->|"deploy"| pe["production env"]
    m -.->|"merge back"| s
```

Rules:

- Every change goes through a PR. CI must pass: ruff, checks, missing migrations, tests on
  PostgreSQL 16, production `check --deploy`, `pip-audit`, Docker build + smoke test.
- Dependabot opens weekly PRs against `staging`.
- Hotfixes on `main` are merged back into `staging` right away.
- Migrations must stay backwards compatible with the version still running (add first,
  remove in a later release), because the release step runs before the new code serves traffic.

## 2. What an environment needs

| Piece | Minimum | Notes |
| --- | --- | --- |
| Container runtime | Docker 24+ with Compose v2, or any platform that runs one image with different commands | Fly.io, Render, ECS, Kubernetes, a VM… |
| PostgreSQL | 16 | managed service recommended (backups, PITR) |
| Redis | 7 | broker only, no persistence needed; managed or a container |
| Reverse proxy | TLS termination, serves the SPA, forwards `/api`, `/admin`, `/static` | Caddy, nginx, a cloud load balancer |
| Public HTTPS hostname | e.g. `erp.example.com` | Shopify delivers webhooks to it |
| Shopify custom app | client ID + secret, scopes `read_products`, `read_inventory`, `read_orders` (plus `read_all_orders` to import orders older than 60 days) | one app for every connected store (ADR 0001) |
| Sentry project | optional | DSN |

Processes (one image, four roles):

| Role | Command | Count |
| --- | --- | --- |
| release | `python manage.py migrate --noinput` | once per deploy, before the others start |
| web | image default (`gunicorn config.wsgi:application --config gunicorn.conf.py`) | 1+ |
| celery_worker | `celery -A config worker -Q default,webhooks,sync,notifications --concurrency=4` | 1+ |
| celery_beat | `celery -A config beat --schedule=/tmp/celerybeat-schedule` | **exactly 1** |

## 3. Configuration

Start from [`.env.example`](../../.env.example); every variable is explained in
[`configuration.md`](configuration.md). Production settings **refuse to start** when a required
value is missing.

Required:

```dotenv
DJANGO_SECRET_KEY=<50+ random chars>
SHOPIFY_TOKEN_ENCRYPTION_KEY=<random, different from the secret key; back it up separately>
DJANGO_ALLOWED_HOSTS=erp.example.com
DJANGO_CSRF_TRUSTED_ORIGINS=https://erp.example.com
POSTGRES_DB=shopflow
POSTGRES_USER=shopflow
POSTGRES_PASSWORD=<strong>
POSTGRES_HOST=<db host>
CELERY_BROKER_URL=redis://<redis host>:6379/0
SHOPIFY_CLIENT_ID=<app client id>
SHOPIFY_CLIENT_SECRET=<app client secret>
SHOPIFY_WEBHOOK_BASE_URL=https://erp.example.com
```

Behind a reverse proxy (almost always):

```dotenv
DJANGO_BEHIND_PROXY=true            # trust X-Forwarded-Proto, NUM_PROXIES defaults to 1
DJANGO_NUM_PROXIES=1                # number of YOUR proxies; wrong values break rate limiting
GUNICORN_FORWARDED_ALLOW_IPS=<proxy IP or Docker gateway IP>
```

Recommended: `SENTRY_DSN`, `SENTRY_ENVIRONMENT=staging|production`, `WEB_CONCURRENCY`,
`CELERY_WORKER_CONCURRENCY`.

Generate secrets:

```bash
python -c "import secrets; print(secrets.token_urlsafe(50))"   # DJANGO_SECRET_KEY
python -c "import secrets; print(secrets.token_urlsafe(32))"   # SHOPIFY_TOKEN_ENCRYPTION_KEY
```

Keep secrets in the platform's secret store (or a `chmod 600` `.env` on the VM), never in git.
Losing `SHOPIFY_TOKEN_ENCRYPTION_KEY` means every shop must reconnect; rotating it is not
supported yet (V2-32).

## 4. First deployment on a single VM (Docker Compose + Caddy)

This is the simplest complete setup: one Linux VM, the repository's `docker-compose.yml`
(PostgreSQL and Redis as containers), Caddy on the host for TLS and the SPA.

**On Oracle Cloud (free Ampere VM)** follow [`deploy-oracle-cloud.md`](deploy-oracle-cloud.md):
it adds the Oracle-specific steps (two firewalls, shape, reserved IP) and uses the files in
`deploy/` (`env.production.example`, `Caddyfile.example`, `backup.sh`).

### 4.1 Prepare the VM

```bash
sudo apt update && sudo apt install -y docker.io docker-compose-v2 caddy git
sudo usermod -aG docker $USER && newgrp docker
git clone https://github.com/numa-alset/shopflow-BIOMedical.git /srv/shopflow
cd /srv/shopflow && git checkout main     # V2 must be merged into main first; staging for a staging VM
```

DNS: point `erp.example.com` at the VM. Open ports 80 and 443 only.

### 4.2 Configure

```bash
cp deploy/env.production.example .env && chmod 600 .env   # NOT .env.example (development)
# fill in section 3; the template already contains:
#   WEB_PORT=127.0.0.1:8000           → gunicorn only reachable from the host (Caddy)
#   DJANGO_BEHIND_PROXY=true
#   GUNICORN_FORWARDED_ALLOW_IPS=*    → safe ONLY because the port is bound to 127.0.0.1
#   POSTGRES_HOST / CELERY_BROKER_URL are set by compose for its own db/redis services
```

### 4.3 Build and start

```bash
export GIT_SHA=$(git rev-parse HEAD)     # becomes the image tag and the Sentry release
docker compose build
docker compose up -d                     # db, redis → migrate (once) → web, worker, beat
docker compose ps                        # migrate "exited (0)", the rest healthy
docker compose exec web python manage.py createsuperuser
```

### 4.4 Build the dashboard

```bash
cd frontend && npm ci && npm run build   # → frontend/dist (API base URL defaults to /api)
sudo mkdir -p /srv/shopflow-web && sudo cp -r dist/* /srv/shopflow-web/
```

### 4.5 Caddy (`/etc/caddy/Caddyfile`)

The backend has no CORS configuration on purpose: the SPA and the API share one origin.

```caddyfile
erp.example.com {
    encode gzip

    # /metrics is deliberately NOT forwarded: Prometheus scrapes the container directly.
    @backend path /api/* /admin/* /static/* /healthz /readyz
    handle @backend {
        reverse_proxy 127.0.0.1:8000
    }

    handle {
        root * /srv/shopflow-web
        try_files {path} /index.html
        file_server
    }
}
```

```bash
sudo systemctl reload caddy              # obtains the TLS certificate automatically
curl https://erp.example.com/readyz      # {"status": "ok", "detail": "ok"}
```

(nginx works the same way: `location ~ ^/(api|admin|static)/ { proxy_pass http://127.0.0.1:8000; proxy_set_header X-Forwarded-Proto $scheme; proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for; proxy_set_header Host $host; }`, plus `try_files $uri /index.html` for the SPA.)

### 4.6 Connect the Shopify stores

1. Sign in to the dashboard with a **staff** account (the superuser). Without a shop it shows
   "Add your first store"; later stores: **Shop connection** → **Add another store** (or
   `POST /api/shops/` with `name` and `domain`). All stores must belong to the Shopify
   organization of the app, and the app must be installed on each (ADR 0001).
2. Adding a store makes you its owner, tests the connection, creates the webhook subscriptions
   for `SHOPIFY_WEBHOOK_BASE_URL` and queues the first catalog sync (which also opens alerts
   for variants already low or oversold). A failed test keeps the store with the reason;
   install the app, then **Test connection**: the same steps follow.
3. By hand, if needed:

   ```bash
   docker compose exec web python manage.py sync_shopify_products --shop-id 1
   docker compose exec web python manage.py refresh_stock_alerts --shop-id 1
   ```

4. GDPR compliance webhooks (`customers/data_request`, `customers/redact`, `shop/redact`) are
   **not** created per shop. Set them once in the app's configuration in the Shopify Dev
   Dashboard / Partner Dashboard, all pointing at
   `https://erp.example.com/api/shopify/webhooks/`.

### 4.7 Scheduled jobs

Celery Beat runs everything; no cron is needed for the application:

| Job | When (UTC) | Task |
| --- | --- | --- |
| Webhook sweeper | every 60 s | `shopify.requeue_due_events` |
| Notification dispatch | every 60 s | `notifications.dispatch_due` |
| Catalog sync (V2-37) | 01:45 | `shopify.sync_catalog_all` |
| Order sync (V2-22) | 02:10 | `shopify.sync_orders_all` |
| Inventory reconciliation | 02:30 | `shopify.reconcile_inventory_all` |
| Webhook subscription sync | 03:15 | `shopify.sync_webhook_subscriptions_all` |
| Customer data retention (GDPR) | 04:00 | `shopify.apply_customer_data_retention` |

Run the retention by hand with `python manage.py apply_customer_data_retention --dry-run`.

### 4.8 Backups (until V2-30)

The compose database lives in the `pgdata` volume. `deploy/backup.sh` does the dump below with
a check and a retention period (see the Oracle guide §8). At minimum:

```cron
30 1 * * * deploy cd /srv/shopflow && docker compose exec -T db pg_dump -U shopflow -Fc shopflow > /srv/backups/shopflow-$(date +\%F).dump
```

Copy the dumps off the VM, keep `SHOPIFY_TOKEN_ENCRYPTION_KEY` in a separate safe place, and
test a restore (`pg_restore -d shopflow --clean <file>`) before you rely on it. For real
production prefer a managed PostgreSQL with point-in-time recovery.

## 5. Routine deployment (new version)

```bash
cd /srv/shopflow
git fetch && git checkout <release tag or main> && git pull
export GIT_SHA=$(git rev-parse HEAD)
docker compose build
docker compose run --rm migrate          # release step: migrations first
docker compose up -d                     # recreates web, worker, beat with the new image
docker compose ps
```

Workers keep old code until restarted; `up -d` recreates them because the image changed.
If the dashboard changed: rebuild `frontend/dist` and copy it again.

### Verify

1. `curl https://erp.example.com/readyz` → `{"status": "ok", ...}`; then
   `docker compose exec web python manage.py check_shop_scoping`.
2. `docker compose exec celery_worker celery -A config inspect ping` → `1 node online`.
3. `docker compose exec web python manage.py sentry_test` (if Sentry is set) → event with the new release.
4. Change something in the Shopify store: logs show `Shopify webhook stored` and then
   `Webhook event processed` with the same `correlation_id`.
5. Admin → Shopify webhook events: no growing `pending` / `retry` backlog, no new `dead`.

### Rollback

```bash
git checkout <previous tag> && export GIT_SHA=$(git rev-parse HEAD)
docker compose build && docker compose up -d
```

If the bad release added a migration that the old code can't live with, first run
`docker compose run --rm web python manage.py migrate <app> <previous_migration>` with the
**new** image, then deploy the old one.

## 6. Other platforms

Any platform works if it can run the same image with four commands and a one-off release task:

| Concept | Kubernetes | ECS / Fargate | Fly.io / Render |
| --- | --- | --- | --- |
| release | `Job` (or Helm pre-upgrade hook) | one-off task before service update | `release_command` / pre-deploy command |
| web | `Deployment` + `Service`, readiness `/readyz`, liveness `/healthz` | service behind ALB, target health `/readyz` | web service, health check `/readyz` |
| worker | `Deployment`, liveness `celery inspect ping` | service, no load balancer | worker / background service |
| beat | `Deployment` with `replicas: 1`, `strategy: Recreate` | service with desired count 1 | one machine / one instance |
| secrets | `Secret` | Secrets Manager / SSM | platform secrets |

`/healthz` and `/readyz` answer over plain HTTP from any host (they run before
`ALLOWED_HOSTS` and the HTTPS redirect), so load balancer probes work without extra config.

## 7. Operations quick reference

| Situation | Action |
| --- | --- |
| Dead webhook events | fix the cause, then `replay_webhook_events --all-dead [--topic …]` or the admin action |
| Redis / Celery down | webhooks are still stored; bring Redis back, the sweeper drains the backlog. Long outage: `process_shopify_webhooks --watch` |
| Stock looks wrong | `reconcile_inventory --shop-id N`, check the `ReconciliationRun` and `InventoryMovement` history |
| Products missing | Shop connection → **Sync catalog now** (or `sync_shopify_products --shop-id N`); the nightly sync at 01:45 UTC catches up too |
| Orders missing or outdated | Shop connection → **Sync orders now** (or `sync_shopify_orders --shop-id N`); nightly at 02:10 UTC. Orders older than 60 days need the `read_all_orders` scope |
| Negative stock / "oversold" | valid Shopify data (inventory policy *continue selling*). An oversold alert is open until stock is back at 0 or more |
| Webhooks stopped arriving | `sync_webhook_subscriptions --shop-id N`; check `WebhookSubscription` status and `last_error` |
| Shop shows `error` | read `shopify_last_error`; fix credentials; Test connection again |
| App uninstalled by mistake | reinstall the app, set the shop `is_active` in admin, Test connection (recreates subscriptions) |
| Login rate limit hits everyone | `DJANGO_NUM_PROXIES` / `GUNICORN_FORWARDED_ALLOW_IPS` wrong: all clients look like the proxy |
| Secrets leaked | rotate `DJANGO_SECRET_KEY` (logs everyone out) and the Shopify app secret; the token key can't be rotated yet (V2-32) |
