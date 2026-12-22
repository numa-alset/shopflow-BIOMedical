# Architecture overview

ShopFlow BIOMedical is an internal ERP backend for stores in our own Shopify organization.
Shopify owns products, prices and stock. ShopFlow mirrors them, adds what Shopify lacks
(minimum stock, low-stock alerts, stock history, a reliable order inbox, an audit trail) and
shows it in a React dashboard.

This page is the map. The detailed rules live in [`../ARCHITECTURE.md`](../ARCHITECTURE.md);
the diagrams for data, flows and lifecycles are in:

| Document | What it shows |
| --- | --- |
| [`data-model.md`](data-model.md) | ER diagram and UML class diagram of every model |
| [`sequences.md`](sequences.md) | UML sequence diagrams for the important flows |
| [`state-machines.md`](state-machines.md) | Lifecycles: webhook event, shop connection, alert, reconciliation run, privacy request |
| [`../adr/0001-shop-connection-model.md`](../adr/0001-shop-connection-model.md) | Why client credentials and own stores only |

All diagrams are [Mermaid](https://mermaid.js.org/); GitHub renders them in place.

---

## 1. System context (C4 level 1)

Who and what talks to ShopFlow.

```mermaid
flowchart LR
    staff(["Warehouse staff<br/>(owner / admin / staff role)"])
    ops(["Operator / developer<br/>(Django staff user)"])

    subgraph shopflow["ShopFlow BIOMedical"]
        sf["ERP backend + dashboard"]
    end

    shopify[("Shopify<br/>Admin GraphQL API<br/>+ webhooks")]
    sentry[("Sentry<br/>error tracking")]
    notify[("Slack + admin e-mail<br/>(planned, V2-18)")]

    staff -- "dashboard: stock, low stock,<br/>orders, minimum stock" --> sf
    ops -- "Django admin, manage.py,<br/>replay, reconcile" --> sf
    sf -- "OAuth client credentials,<br/>GraphQL reads, webhook subscriptions" --> shopify
    shopify -- "HMAC-signed webhooks<br/>products, inventory, orders,<br/>app/uninstalled, GDPR" --> sf
    sf -. "unhandled errors,<br/>dead webhook events" .-> sentry
    sf -. "alerts (outbox ready)" .-> notify
```

## 2. Containers (C4 level 2)

What runs in production. One Docker image runs every Python role.

```mermaid
flowchart TB
    browser(["Browser"])
    shopify[("Shopify")]

    subgraph edge["Edge"]
        proxy["Reverse proxy / load balancer<br/>TLS termination<br/>serves the SPA build, forwards /api /admin"]
    end

    subgraph app["ShopFlow (one image: shopflow-backend:&lt;sha&gt;)"]
        release["release (one-off)<br/>manage.py migrate"]
        web["web<br/>gunicorn + Django REST<br/>/api, /admin, /healthz, /readyz"]
        worker["celery_worker<br/>queues: webhooks, sync,<br/>notifications, default"]
        beat["celery_beat<br/>exactly ONE<br/>sweeper 60 s, reconcile 02:30,<br/>subscriptions 03:15, retention 04:00 UTC"]
    end

    spa["React + Vite SPA<br/>(frontend/)"]
    pg[("PostgreSQL 16<br/>source of truth for ERP data<br/>+ webhook outbox")]
    redis[("Redis 7<br/>Celery broker only")]
    sentry[("Sentry")]

    browser --> proxy
    proxy --> spa
    proxy -->|"/api/*, /admin/*"| web
    shopify -->|"POST /api/shopify/webhooks/"| proxy
    web --> pg
    web -->|"enqueue after commit<br/>(retry=False)"| redis
    beat -->|"schedule"| redis
    redis --> worker
    worker --> pg
    worker -->|"GraphQL"| shopify
    web -->|"connection test,<br/>manual sync"| shopify
    release --> pg
    web -.-> sentry
    worker -.-> sentry
```

Key properties:

- **The database row is the outbox.** Redis only carries "process event N". If Redis is down,
  webhooks are still accepted and stored; the sweeper re-sends them when Redis is back.
- **No result backend.** Task state lives in PostgreSQL (`ShopifyWebhookEvent`, `ReconciliationRun`).
- **Exactly one Beat**, or every scheduled job runs twice.
- **Stateless web.** Any number of gunicorn containers can run behind the proxy.

## 3. Backend components (C4 level 3)

Django apps grouped by layer. Arrows between groups mean "calls"; inside a group, the box
lists the module that owns each job.

```mermaid
flowchart TB
    subgraph http["HTTP layer (thin)"]
        direction LR
        accounts["accounts<br/>JWT login / refresh,<br/>per-IP throttles, register"]
        views["products · orders · shops<br/>views + serializers"]
        receiver["shopify.views<br/>webhook receiver,<br/>test-connection, disconnect"]
        admin["Django admin<br/>read-only logs, replay action"]
    end

    subgraph async["Async entry points"]
        direction LR
        tasks["shopify.tasks (Celery)"]
        cmds["management commands"]
    end

    subgraph webhook["Webhook pipeline"]
        direction LR
        wev["webhook_events<br/>state machine, claim"] --> worker["webhook_worker<br/>run_claimed_event"] --> handlers["webhooks.handlers<br/>topic dispatcher"]
    end

    subgraph domain["Domain services"]
        direction LR
        psync["product_sync<br/>product_payloads<br/>product_deletion"]
        isync["inventory_sync"]
        osync["order_sync"]
        recon["reconciliation"]
        subs["webhook_subscriptions"]
        privacy["privacy (GDPR)"]
        shopsvc["shops.services"]
    end

    subgraph core["Core rules (single writers)"]
        direction LR
        stock["inventory.services<br/>record_stock_change"] --> alerts["inventory.alerts"]
        audit["audit.services.record"]
    end

    client["shopify.client.ShopifyClient<br/>the only HTTP client to Shopify"]
    db[("PostgreSQL models")]
    common["apps.common: logging, redaction,<br/>request IDs, Sentry, health"]

    http --> webhook
    http --> domain
    async --> webhook
    async --> domain
    handlers --> domain
    domain --> core
    domain --> client
    core --> db
    webhook --> db
    domain --> db
    common -.- http
    common -.- async
```

| Component | Module | Owns |
| --- | --- | --- |
| Webhook receiver | `apps/shopify/views.py` | HMAC check, store, enqueue after commit |
| Event state machine | `apps/shopify/services/webhook_events.py` | every status change, claiming, replay |
| Worker | `apps/shopify/services/webhook_worker.py` | one transaction per event, retry/dead decision |
| Dispatcher | `apps/shopify/webhooks/handlers.py` | topic → handler, active-shop check |
| Retry policy | `apps/shopify/services/retry_policy.py` | backoff, what is retryable |
| Shopify client | `apps/shopify/client.py` | tokens, retries, throttling, typed errors |
| Product sync | `apps/shopify/services/product_sync.py`, `product_payloads.py`, `product_deletion.py` | catalog mirror, soft delete/restore |
| Order sync | `apps/shopify/services/order_sync.py`, `order_payloads.py` | order mirror: webhooks, full sync, soft delete |
| Inventory sync | `apps/shopify/services/inventory_sync.py` | one variant per inventory event |
| Orders | `apps/shopify/services/order_sync.py` | idempotent order import |
| Reconciliation | `apps/shopify/services/reconciliation.py` | nightly drift repair |
| Subscriptions | `apps/shopify/services/webhook_subscriptions.py` | required topics per shop |
| Privacy | `apps/shopify/services/privacy.py` | GDPR webhooks, retention |
| Shops | `apps/shops/services.py`, `permissions.py`, `fields.py` | connection health, memberships, roles, token encryption |
| Stock writer | `apps/inventory/services.py` | `record_stock_change` + movement history |
| Alerts | `apps/inventory/alerts.py` | alert lifecycle + notification outbox |
| Audit | `apps/audit/services.py`, `context.py` | append-only audit log |
| Cross-cutting | `apps/common/` | JSON logs, redaction, request IDs, Sentry, `/healthz` `/readyz` |
| Notifications | `apps/notifications/` | outbox, routing, Slack + e-mail adapters (V2-18) |
| Management API | `apps/management/` | `/api/manage/…` operator endpoints + OpenAPI (V2-19) |

### Layer rules

| Layer | May do | Must not do |
| --- | --- | --- |
| Views / serializers | authenticate, resolve `request.shop`, validate, call one service, serialize | business rules, Shopify calls, direct stock writes |
| Tasks / commands | look up IDs, call a service, log the result | hold business logic (tasks are thin wrappers) |
| Services | own transactions, locking, audit entries, rules | read `request` (context comes from middleware/contextvars) |
| `ShopifyClient` | all HTTP to Shopify, retries, throttling, token refresh | know about webhooks or models other than `Shop` |
| `record_stock_change` | the only code that writes `ProductVariant.inventory_quantity` | — |
| `webhook_events` | the only code that changes `ShopifyWebhookEvent.status` | — |

## 4. Request pipeline

Middleware order matters (see `config/settings/base.py`):

```mermaid
flowchart LR
    req(["request"]) --> health{"/healthz or /readyz?"}
    health -- yes --> hresp(["200 / 503<br/>no host check, no HTTPS redirect,<br/>no auth, not logged"])
    health -- no --> rid["RequestIdMiddleware<br/>X-Request-ID, one log line"]
    rid --> auditctx["AuditContextMiddleware<br/>client IP (NUM_PROXIES), request ID"]
    auditctx --> sec["SecurityMiddleware<br/>HTTPS redirect, HSTS"]
    sec --> wn["WhiteNoise<br/>static files"]
    wn --> dj["sessions, common, CSRF,<br/>auth, messages, clickjacking"]
    dj --> drf["DRF view<br/>JWT auth, throttles,<br/>ShopMembershipPermission"]
```

## 5. Deployment view

```mermaid
flowchart TB
    subgraph ci["GitHub"]
        pr["Pull request → staging"]
        actions["Actions CI<br/>ruff, check, makemigrations --check,<br/>migrate + tests on Postgres 16,<br/>check --deploy, pip-audit,<br/>docker build + smoke test"]
        dep["Dependabot (weekly → staging)"]
    end

    subgraph host["Docker host / VM (or any container platform)"]
        direction TB
        c_db[("db: postgres:16-alpine<br/>volume pgdata")]
        c_redis[("redis:7-alpine")]
        c_mig["migrate (runs once)"]
        c_web["web :8000"]
        c_worker["celery_worker"]
        c_beat["celery_beat"]
        c_db --> c_mig --> c_web & c_worker & c_beat
        c_redis --> c_web & c_worker & c_beat
    end

    pr --> actions -->|"merge"| img["docker build<br/>--build-arg GIT_SHA"]
    dep --> pr
    img --> host
```

Branch flow: `feature/V2-xx-*` → PR → `staging` (CI must pass) → release to `main`/`prod`.
See [`../guides/deployment.md`](../guides/deployment.md).

## 6. Quality attributes and where they come from

| Attribute | Mechanism | Task |
| --- | --- | --- |
| No lost webhooks | store first, outbox row, sweeper every 60 s | V2-11, V2-15 |
| No duplicate effects | unique `(shop, webhook_id)`, claim with `SKIP LOCKED`, idempotent handlers | V2-12 |
| Poison messages can't loop | backoff + max attempts → `dead`, replay | V2-13 |
| Shopify outages / throttling | client retries, `Retry-After`, GraphQL cost budget | V2-24 |
| Correct stock | single writer + movement history + nightly reconciliation | V2-10, V2-07, V2-23 |
| Tenant isolation | `shop` FK everywhere, shop-scoped constraints, membership permission | V2-03, V2-04 |
| Security | JWT, roles, per-IP throttles, encrypted tokens, HMAC, prod guards | V2-02, V2-26, V2-03 |
| Traceability | request/correlation IDs, JSON logs, audit trail, Sentry | V2-17, V2-20, V2-28 |
| Privacy | data minimisation, retention, GDPR webhooks, redaction | V2-29 |
| Operability | Docker, health checks, CI, runbooks | V2-25, V2-27 |
