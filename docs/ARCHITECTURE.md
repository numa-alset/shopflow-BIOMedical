# Architecture

## Goal

Give the warehouse team one place to see stock against minimum levels and to
receive Shopify orders reliably, without making the ERP a second source of truth
for stock.

## Ownership of data

| Data | Owner | Why |
| --- | --- | --- |
| Products, variants, prices, stock quantities | **Shopify** | The shop sells from it; the ERP mirrors it. |
| Minimum stock per variant | **ERP** | Shopify has no such field (V2-08 may move it to a metafield). |
| Orders | **Shopify** creates, **ERP** stores and processes | Orders are imported, never created locally. |
| Stock status | **Derived** | Computed from the two above, never stored, so it can't drift. |

Consequences: the product API is read-only, sync never overwrites `minimum_stock`,
and stock is never decremented locally when an order arrives (Shopify already did it
and will tell us via sync/webhook).

## Layers

```text
HTTP (views, serializers, permissions)      apps/*/views.py, apps/shops/permissions.py
        │
Services (business rules, transactions)     apps/*/services/, apps/shops/services.py
Selectors (read queries, shop-scoped)       apps/products/selector/
        │
Models (constraints, derived properties)    apps/*/models.py
        │
Integration (Shopify only)                  apps/shopify/client.py, services/product_sync.py
```

- Views stay thin: authenticate, resolve the shop, validate input, call a service, serialize.
- Services own transactions and rules (`update_variant_minimum_stock`, `OrderSyncService`, `check_shop_connection`).
- Only `ShopifyClient` talks HTTP to Shopify. Services take an injectable client/product source,
  which is how tests mock Shopify and how `seed_demo_data` reuses the real sync code offline.

## Stock status rule

```python
if quantity <= 0:              "out_of_stock"     # always critical, even without a minimum
elif minimum is None:          "not_configured"   # e.g. NL-KOCHER-X
elif quantity < minimum:       "low_stock"        # e.g. NL-FLASCHE-75 (3 < 50)
else:                          "normal"           # equal to minimum counts as normal
```

The same rule exists as a model property (for display) and as ORM filters in
selectors/views (for `low-stock/` and `out-of-stock/` queries), and is tested in both places.

### Low-stock alerts (V2-09)

`apps/inventory/alerts.py` turns the rule into alerts with a lifecycle. Alerts are **opt-in**:
only variants with a `minimum_stock` get them (an out-of-stock variant without a minimum is
still shown as `out_of_stock`, but no alert is opened, so first syncs don't flood the inbox).

- `evaluate_stock_alerts(variant)` runs inside `record_stock_change` and
  `update_variant_minimum_stock`, with the variant row locked, in the same transaction. A
  rolled-back or retried webhook therefore never leaves a second alert.
- One `InventoryAlert` stays `active` while the variant is low; it is `resolved` when stock is
  back at or above the minimum, when the minimum is removed, or when the variant is
  soft-deleted. Low → out of stock resolves the low alert and opens an out-of-stock one.
- A partial unique constraint allows one active alert per (variant, kind).
- Notifications (V2-18) use the alert as an outbox: `pending_open_notifications()` /
  `pending_resolution_notifications()` list what still needs a message, and
  `mark_alert_notified(alert, resolution=False)` records it with a guarded update, so a
  message is recorded at most once.
- `manage.py refresh_stock_alerts --shop-id N | --all` opens alerts for variants that were
  already low before alerts existed.

### Notifications (V2-18)

`apps/notifications` tells people when something needs them, over Slack and e-mail.

- **Outbox**: `notify()` writes one `Notification` per routed channel inside the caller's
  transaction; after commit, `notifications.send_notification` is enqueued. A unique
  `(channel, dedupe_key)` means each fact is sent once per channel.
- **Routing**: defaults per event type in `events.DEFAULT_CHANNELS`; e-mail only from
  `NOTIFICATION_EMAIL_MIN_SEVERITY` (`warning`) up; `NotificationRoute` overrides per shop.
  Channels that aren't configured get no rows.
- **Adapters**: `SlackNotifier` (incoming webhook or bot token) and `EmailNotifier` (Django
  e-mail → the shop's active owners/admins, BCC). Both raise typed errors: retryable,
  permanent, or no recipients.
- **Sending**: claim with `SKIP LOCKED` and a lease, send, `sent`; retryable errors back off
  (60 s × 2^n, max 1 h) up to 5 attempts, then `failed`; permanent errors `failed` at once.
- **Producers**: the Beat job `notifications.dispatch_due` (60 s) drains the alert and
  reconciliation outboxes and re-sends lost messages; the worker reports dead webhook events;
  shop services report connection errors (once per day) and uninstalls. `safe_notify()` keeps
  any notification problem away from webhook processing.

### Management API (V2-19)

`apps/management` exposes `/api/manage/…` for operators and the future dashboard: webhook
events (filters, stats, dead view, replay), notifications (resend, routing), subscriptions
(health, sync), alerts and minimum stock, reconciliation (history, run now), shop status and
the audit log. Views are thin wrappers over the same audited services the admin and commands
use. Reads need shop membership, writes `owner`/`admin`. OpenAPI via drf-spectacular at
`/api/schema/` (Swagger UI `/api/docs/`). Reference: [guides/management-api.md](guides/management-api.md).

### Monitoring (V2-21)

Prometheus metrics in `apps/common/metrics.py`: counters and histograms where things happen
(receiver, worker, Shopify client, notification sender), and state gauges read from
PostgreSQL/Redis at scrape time (events and notifications per status, Celery queue depth).
`/metrics` is answered by middleware before host checks and the HTTPS redirect, for
private-network clients or with `METRICS_TOKEN`. Multi-process servers share
`PROMETHEUS_MULTIPROC_DIR`; the worker serves its own endpoint. OpenTelemetry tracing is
opt-in (`OTEL_EXPORTER_OTLP_ENDPOINT`) and links receiver → Celery → Shopify → notification
with `shopflow.correlation_id`. Dashboard and alert rules: `deploy/monitoring/`, guide:
[guides/monitoring.md](guides/monitoring.md).

## Shopify integration

**Auth.** Client-credentials grant per shop. The token and expiry are stored on the `Shop`,
encrypted with Fernet using `SHOPIFY_TOKEN_ENCRYPTION_KEY` (deliberately separate from
`DJANGO_SECRET_KEY` so rotating one doesn't break the other). Tokens are reused until
60 seconds before expiry, and are excluded from admin and API output.

**Reads.** GraphQL Admin API, cursor-paginated for products (50/page) and variants
(100/page, with a follow-up query when a product has more).

**API resilience** (V2-24, `apps/shopify/client.py`):

| Shopify answer | Client behaviour | Error raised (if it still fails) |
| --- | --- | --- |
| Timeout / connection error | retry with backoff (up to `SHOPIFY_HTTP_MAX_RETRIES`, 3) | `ShopifyRetryableError` |
| HTTP 429 / 5xx | wait `Retry-After` (or backoff) and retry; a wait over `SHOPIFY_HTTP_MAX_RETRY_WAIT_SECONDS` (10) is not slept through | `ShopifyRetryableError` |
| HTTP 401 | fetch a new token once, retry | `ShopifyPermanentError` |
| Other HTTP 4xx | no retry | `ShopifyPermanentError` (`status_code` set) |
| GraphQL `THROTTLED` (HTTP 200) | wait until the cost budget covers the query, retry | `ShopifyRetryableError` |
| Other GraphQL `errors`, mutation `userErrors` | no retry (`raise_for_user_errors`) | `ShopifyPermanentError` |
| Invalid JSON / unexpected shape | — | `ShopifyAPIError` |

- Timeouts are split: connect 5s, read 30s (`SHOPIFY_HTTP_CONNECT_TIMEOUT_SECONDS` /
  `_READ_TIMEOUT_SECONDS`).
- The client keeps the last reported `throttleStatus`. Before a query it waits if the
  budget, restored over the time since, is below the last query's cost.
- Token refresh locks the `Shop` row: concurrent workers refresh once and reuse each
  other's token.
- Error messages carry the call and HTTP status only, never tokens, secrets or response bodies.
- In the webhook retry policy, `ShopifyPermanentError` sends the event straight to `dead`;
  `ShopifyRetryableError` and plain `ShopifyAPIError` use the normal backoff.

**Logging** (V2-17, `apps/common/`):

- `DJANGO_LOG_FORMAT=json` (production default) writes one JSON object per line: `timestamp`,
  `level`, `logger`, `message`, plus context and `extra` fields. `console` (development) writes
  readable lines with the fields in brackets.
- `RequestIdMiddleware` (first in `MIDDLEWARE`) uses an incoming `X-Request-ID` only if it is
  short and harmless, otherwise it generates one. It binds the ID to every log line of the
  request, returns it in the response, and logs one line per request (method, path without
  query string, status, `duration_ms`). Django's own `django.request` lines get the request ID too.
- The webhook worker binds `event_id`, `webhook_id`, `shop_id`, `topic`, `attempt` and
  `correlation_id` while an event runs, so handler and service logs carry them. It ends with
  `outcome` (`succeeded` / `retry` / `dead`), `duration_ms` and `error_type`. The receiver logs
  the same `correlation_id`, which links receipt and processing.
- **Redaction**: `apps.common.redaction.redact` removes Shopify tokens, bearer tokens,
  `access_token` / `client_secret` / `password` / `token` values, the access-token header, and
  **customer email addresses**. Formatters apply it to the final text, including tracebacks
  and extra fields. Stored `last_error` uses the same function.
- Context lives in `contextvars` (`bind_log_context`). Ruff rule `T20` forbids `print()`.

**Runtime** (V2-27, [`runbooks/deploy.md`](runbooks/deploy.md)): one Docker image (multi-stage,
non-root, static files collected at build and served by WhiteNoise) runs these roles:
`migrate` as a separate release step, `web` (gunicorn, `gunicorn.conf.py`), `celery_worker`
(webhooks and scheduled jobs) and exactly one `celery_beat` (V2-14, V2-15).
`docker-compose.yml` wires them with PostgreSQL and Redis.
`HealthCheckMiddleware` answers `/healthz` (liveness, no DB) and `/readyz` (DB and
migrations) first in the middleware stack, so probes skip host validation, the HTTPS
redirect, authentication and request logging. CI builds the image and smoke-tests it.
**Background tasks** (V2-14, `config/celery.py`): Celery with Redis as the broker. Tasks are
thin wrappers around services; state lives in the database, so no result backend is used.

- **Queues**, routed by each task's explicit `name=` (`CELERY_TASK_ROUTES`), so moving code
  never breaks routing or Beat:

  | Queue | Tasks |
  | --- | --- |
  | `webhooks` | `shopify.process_webhook_event` (V2-15) |
  | `sync` | `shopify.reconcile_*`, `shopify.sync_*` |
  | `notifications` | `notifications.*` (V2-18) |
  | `default` | everything else (`common.ping`) |

- **At-least-once delivery**: `acks_late`, `reject_on_worker_lost`, prefetch 1, JSON only. A task
  can run twice, so tasks are idempotent (webhook claiming, V2-12; reconciliation compares and
  writes only differences).
- **Two numbers must stay consistent** (a test enforces both): the hard time limit (300 s) stays
  below `SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS` (600 s), so a killed task's event is only
  claimed again after its lease; the Redis `visibility_timeout` (7200 s) stays above
  `SHOPIFY_WEBHOOK_RETRY_MAX_SECONDS` (3600 s), or a delayed retry is delivered twice.
  `shopify.reconcile_inventory_shop` has its own 1800 s limit (no lease, big catalogs).
- **Beat schedule in code** (`CELERY_BEAT_SCHEDULE`), not `django-celery-beat`: two jobs that rarely
  change, reviewed in git, no extra tables or scheduler; a change needs a deploy. Run exactly one
  Beat process.

  | Job | Task | When (UTC) |
  | --- | --- | --- |
  | Inventory reconciliation | `shopify.reconcile_inventory_all` → one `reconcile_inventory_shop` per active, connected shop | 02:30 daily |
  | Webhook subscriptions | `shopify.sync_webhook_subscriptions_all` → `sync_all_shops()` | 03:15 daily |
  | Webhook sweeper | `shopify.requeue_due_events` (V2-15) | every 60 s |

- Celery keeps the V2-17 logging (`worker_hijack_root_logger = False`); Sentry reports exceptions
  that escape a task (`CeleryIntegration`).
- Tests run eagerly (`CELERY_TASK_ALWAYS_EAGER` when running `manage.py test`), so CI needs no
  Redis. Production refuses eager mode.

**Privacy** (V2-29): see [`PRIVACY.md`](PRIVACY.md) for what customer data is stored and
why, how long it is kept, and the GDPR compliance webhooks (`customers/data_request`,
`customers/redact`, `shop/redact`). These topics are accepted for inactive shops too.
`shop/redact` is refused while the shop is still active.
**Error tracking** (V2-28, `apps/common/sentry.py`): Sentry is enabled only when `SENTRY_DSN`
is set, with `environment` and `release` (`SENTRY_RELEASE` or `GIT_SHA`).

- **Data collection is turned down:** no user identity, cookies, request bodies (webhook bodies
  hold customer data), query strings, stack frame variables or SQL parameters. Request headers
  are limited to an allowlist that leaves out HMAC and token headers.
- `before_send` runs `redact()` over every string in the event.
- **What gets reported:** unhandled request errors (Django integration), and webhook events
  that go **dead**, tagged with `event_id`, `shop_id`, `topic`, `attempt` and `correlation_id`.
  Retries are not reported. Log records do not create Sentry events; they are only breadcrumbs.
- Every request sets the `request_id` tag, which links an issue to its log lines.
- `python manage.py sentry_test` sends a test error to check the setup.
- Tracing is off (`SENTRY_TRACES_SAMPLE_RATE=0`) until V2-21.

**Webhook subscriptions** (V2-16, `apps/shopify/services/webhook_subscriptions.py`):

- `REQUIRED_WEBHOOK_TOPICS` (in `constants.py`) is the one list of topics every shop needs:
  products create/update/delete, inventory levels, orders create, and `APP_UNINSTALLED`.
  No GDPR compliance topics: ADR 0001 keeps client credentials for our own stores.
- `sync_subscriptions(shop)` lists Shopify's subscriptions (paginated) and repairs the
  difference: creates missing topics, updates a wrong callback URL in place, deletes duplicates
  and topics we don't need. Each topic is stored in `WebhookSubscription` (`active` / `missing` /
  `error`, last synced, last error); one failing topic doesn't stop the rest. Every run is audited.
- It runs when a shop first becomes `connected` (best effort, after the connection test),
  on demand with `manage.py sync_webhook_subscriptions --shop-id N | --all`, and daily through
  `sync_all_shops()` from Celery Beat (03:15 UTC, V2-14). `register_shopify_webhooks` is an alias.
- `app/uninstalled` makes the shop inactive and disconnected (token cleared), marks its
  subscriptions `missing` and is audited. The receiver then answers 404 for that shop, and its
  queued events fail as non-retryable. Reactivate the shop in the admin and test the
  connection to reconnect; that also recreates the subscriptions.

**Webhooks: receive fast, process later.**

```text
Shopify ──POST──> /api/shopify/webhooks/
                   1. verify HMAC on the raw body (constant-time compare) ── 401 if bad
                   2. require topic / shop domain / webhook id headers ──── 400 if missing
                   3. resolve the active Shop by normalized domain ──────── 404 if unknown
                   4. get_or_create(shop, webhook_id) ───────────────────── 200 {duplicate: true|false}
                   5. new row only: on_commit → enqueue_event(id) ─────── never fails the request

Celery task shopify.process_webhook_event(id)          (queue "webhooks", V2-15)
                   claim_event(id): FOR UPDATE SKIP LOCKED, due? → processing; else stop
                   → one transaction: topic handler + mark succeeded
                   → on failure: roll back handler writes, then retry or dead (V2-13);
                     a retry sends the next message for next_attempt_at (eta)

Beat → shopify.requeue_due_events (every 60 s)         the sweeper
                   due events older than 60 s → enqueue_event(id) again (max 500 per run)
```

**Asynchronous dispatch** (V2-15): the database row is the outbox, Celery only carries the nudge.

- The receiver sends the message in `transaction.on_commit`, so a worker never looks for a row
  that isn't saved yet, and only for a new event (a duplicate delivery sends nothing). It makes
  no Shopify call and answers in milliseconds.
- `enqueue_event` publishes with `retry=False` (plus a 2 s broker connect timeout): if Redis is
  down, the request still answers 200 and the event waits as `pending`.
- The task claims before it works (`claim_event`), so a duplicate message, an early retry alarm
  or an event another worker holds claims nothing and returns `skipped`.
- One retry policy: V2-13 decides `next_attempt_at`; the task never uses Celery's own retries.
  The next message is scheduled with `eta` after the `retry` status is committed.
- The sweeper re-sends messages for pending events older than 60 s, retries due for more than
  60 s, and processing events past their lease. Whatever was lost (broker down, a lost alarm, a
  dead worker) is processed within about a minute; duplicates are harmless.
- Replaying a dead event (admin, `replay_webhook_events`) sends its message right away.
- `process_shopify_webhooks --watch` is kept as a fallback when Celery is unavailable. It uses
  the same claim and `run_claimed_event`, so it can run next to Celery workers.

**Webhook event lifecycle** (V2-11). `ShopifyWebhookEvent.status`:

```text
pending ──> processing ──> succeeded
               │
               ├──> retry ──(next_attempt_at reached)──> processing …
               └──> dead ──(manual requeue)──> pending
```

- Only `apps/shopify/services/webhook_events.py` changes the status. Each change is a guarded
  `UPDATE … WHERE status = <expected>`: a transition the lifecycle doesn't allow raises
  `InvalidTransition`, and a row another worker already changed raises `StaleEventState`
  instead of being overwritten.
- Each attempt increments `attempts` and sets `started_at`. Failures store `last_error`
  (max 2,000 characters).
- `correlation_id` (UUID) ties together the log lines of one delivery. `triggered_at` comes
  from `X-Shopify-Triggered-At`.
- An index on `(status, next_attempt_at)` serves the worker's "what is due?" query.
- Events are visible (read-only) in the Django admin, filterable by status, topic and shop.

**Concurrency and idempotency** (V2-12):

- **Claiming.** `claim_due_events()` locks due rows with `SELECT … FOR UPDATE SKIP LOCKED`
  and moves them to `processing` in one transaction, so parallel workers always get
  different events. An event still `processing` after `SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS`
  (default 600) is treated as abandoned by a crashed worker and claimed again; that attempt counts.
- **Transaction per event.** The handler's writes and `mark_succeeded` commit together.
  If the handler fails, its partial writes roll back before the event goes to `retry`.
- **Replays are harmless.** Orders: `get_or_create` on `(shop, shopify_order_id)`, and items
  are only written for a new order. Products: `update_or_create` on Shopify IDs.
- **Out of order.** `Product.shopify_updated_at` stores Shopify's `updatedAt`. Older product
  data is skipped (`skipped_stale`); equal or missing timestamps are applied. The product
  handler also locks the local product row *before* fetching from Shopify, so a concurrent
  event waits and then fetches the newer state. This covers inventory-only changes that
  don't bump `updatedAt`.

**Retries and dead letters** (V2-13), in `services/retry_policy.py`:

- A retryable failure waits `base × 2^(attempt-1)` seconds, randomised between half and the
  full value and capped. With the defaults (`SHOPIFY_WEBHOOK_RETRY_BASE_SECONDS=30`,
  `SHOPIFY_WEBHOOK_RETRY_MAX_SECONDS=3600`) that is about 30s, 1m, 2m and 4m.
- After `SHOPIFY_WEBHOOK_MAX_ATTEMPTS` (default 5) the event goes to `dead`.
- Not retryable, so straight to `dead`: `NonRetryableWebhookError` (unsupported topic,
  inactive shop), `NotImplementedError`, Django `ValidationError` (invalid payload). The
  error's cause chain is checked too.
- An event abandoned in `processing` that has used all its attempts goes to `dead` instead
  of being reclaimed, so an event that crashes the worker every time can't loop forever.
- `last_error` is stored with Shopify tokens, bearer tokens and `access_token` /
  `client_secret` / `password` values replaced by `[redacted]`.
- **Replay:** `python manage.py replay_webhook_events --id 42` or
  `--all-dead [--topic …] [--shop-domain …] [--dry-run]`, or the admin action
  "Replay selected dead events". The action needs the
  `shopify.replay_shopifywebhookevent` permission. A replayed event starts again as
  `pending` with a fresh attempt budget.
- Not yet: alerting on `dead` (V2-18), and a replay API with shop roles (V2-19).

Storing first means a slow Shopify API or a bug in a handler never makes the webhook
endpoint slow or failing, and Shopify's retries can't create duplicates.

## Data consistency

- **Duplicate orders**: unique constraint `(shop, shopify_order_id)` + `get_or_create`
  (which handles a concurrent insert by re-reading) + a transaction around order and items.
  A replayed order returns the existing row and creates no items.
- **Duplicate webhooks**: unique `(shop, webhook_id)`.
- **Product webhooks** (V2-05): `products/create` and `products/update` have their own
  handlers. Both read only the product ID and `updated_at` from the payload, then fetch the
  full product from GraphQL so the latest Shopify state wins. Create for an existing product
  updates it, and update for an unknown product creates it. An `updated_at` older than the
  stored one is skipped without calling Shopify. A product already deleted in Shopify is
  skipped (`products/delete` handles it). Variants that Shopify no longer lists are
  soft-deleted (`variants_soft_deleted`).
- **Deletion** (V2-06): `products/delete` soft-deletes the product and its variants
  (`is_deleted`, `deleted_at`). Rows stay, so order lines keep their snapshot and variant link.
  The slug is renamed (`<slug>-deleted-<pk>`), because Shopify lets a new product reuse the
  handle. A duplicate delete changes nothing, and a delete for an unknown product is skipped.
  A later create or update for the same Shopify ID **restores** the product and the variants
  Shopify still lists (`product_restored`).
- **Hiding deleted rows**: read paths use `.alive()` (product and variant API, low/out-of-stock,
  selectors, minimum-stock update). The default manager still returns every row on purpose:
  the sync must find a deleted product to restore it, and a filtering default manager would make
  `update_or_create` collide with the unique constraints. The admin shows deleted rows, with an
  "is deleted" filter.
- **One validated shape**: `services/product_payloads.py` turns GraphQL products and webhook
  payloads into `ProductData` / `VariantData` / `ProductReference`. Bad data raises
  `InvalidShopifyProductData`, which is a `ValidationError`, so the event goes straight to
  `dead`.
- **Sync**: `update_or_create` keyed by Shopify GID inside one transaction per product;
  a bad variant rolls back that product only. Data older than `Product.shopify_updated_at`
  is skipped.
- **Inventory webhooks** (V2-07): `inventory_levels/update` updates only the affected variant
  (`services/inventory_sync.py`); it no longer triggers a full catalog sync. The payload's
  `available` is the stock at *one location*, but the variant stores the *total*, so the handler
  asks Shopify for the inventory item's total with one small GraphQL query. Lookup is by
  `(shop, shopify_inventory_item_id)`. An item unknown locally is matched through the variant
  Shopify returns, and its item ID is filled in. If it is unknown everywhere, the event succeeds
  with a warning (`skipped_unknown_variant`). Deleted variants and events older than
  `ProductVariant.shopify_inventory_updated_at` are skipped without an API call. The variant is
  locked before the fetch (latest state wins), and stock changes go through `record_stock_change`.
- **Stock history** (V2-10): `apps.inventory.services.record_stock_change()` is the only code
  that changes `ProductVariant.inventory_quantity`. It locks the variant, sets the quantity and
  writes an `InventoryMovement` (previous, new, delta, source, webhook event) in one
  transaction. Nothing is written when the quantity is unchanged. Sources: `webhook`
  (product and inventory webhooks, with the event linked), `sync` (manual or bulk sync),
  `reconciliation` (V2-23) and `manual`. A new variant starts at 0, so its first sync is
  recorded as `0 → n`. Movements are append-only (model `save`/`delete` refuse changes,
  admin is read-only). The event link is `SET_NULL`, so purging old webhook events keeps
  the history. Index: `(shop, variant, created_at)`.
- **Reconciliation** (V2-23, `apps/shopify/services/reconciliation.py`): repairs what webhooks
  missed. `reconcile_inventory(shop)` pages through all Shopify variants (`productVariants`,
  100 per page; the client handles throttling) and compares each total with ours. A difference
  is fixed with `record_stock_change(source="reconciliation")`, unless the variant got a stock
  movement after that page was read (a webhook was faster; ours is newer). Only after a complete
  listing are products and variants Shopify no longer lists soft-deleted, and only rows that
  existed and were untouched since the run started. A failure halfway keeps the fixes made so
  far and deletes nothing; an empty listing deletes nothing either. Each run is a
  `ReconciliationRun` (checked, fixed, failed, skipped, unknown, soft-deleted, duration, error).
  A run gets an `attention_reason` when it fixes `RECONCILIATION_ALERT_FIX_THRESHOLD` (25)
  variants or more, or ends a streak of `RECONCILIATION_ALERT_FAILURE_STREAK` (3) failures;
  V2-18 notifies on those and sets `notified_at`. Manual runs
  (`manage.py reconcile_inventory --shop-id N | --all`) are audited. The nightly job
  runs from Celery Beat at 02:30 UTC as one task per active, connected shop (V2-14).
- **Order lines** keep `sku_snapshot`, `product_title_snapshot`, and `unit_price` so history
  stays correct if the product is renamed or deleted. The variant FK is `SET_NULL`.
- **Minimum stock** updates use `select_for_update`.
- **Tenant isolation**: every domain table has a `shop` FK and shop-scoped unique constraints.
  `ShopMembershipPermission` resolves `request.shop`; every queryset filters by it.

## Error handling at the Shopify boundary

| Failure | Behaviour |
| --- | --- |
| Missing/invalid config | `ImproperlyConfigured` → 503 from the API, command fails fast |
| Network / HTTP / invalid JSON / GraphQL errors | `ShopifyAPIError` → 502, shop marked `error` with `last_error` |
| Bad webhook signature | 401, nothing stored |
| Handler failure (retryable) | event → `retry` with backoff; `dead` after `SHOPIFY_WEBHOOK_MAX_ATTEMPTS` (5) |
| Handler failure (not retryable) | event → `dead` at once (unsupported topic, invalid payload, inactive shop) |
| Invalid payload values | `ValidationError` before anything is written |

Generic messages are returned to API clients; details go to logs.

## Security

- JWT auth everywhere except login/refresh and the HMAC-protected webhook.
- Role-based permissions per shop: staff read, owner/admin write.
- Registration is restricted to Django staff.
- Throttling: login 10/min and token refresh 30/min per client IP, anon 100/h, user 1000/h (V2-26).
- Production refuses to start without secrets, explicit hosts, Postgres, and the token key; enables
  HTTPS redirect, secure cookies, HSTS, and optionally trusts a proxy's `X-Forwarded-Proto`.
- No secrets in code; `.env` is git-ignored.

### Audit trail (V2-20)

`apps.audit` records who did what for every sensitive action in an append-only `AuditLog`
(actor or `system`, shop, action, entity, before/after, IP, request ID). Services write the
entry with `apps.audit.services.record(...)`, inside the same transaction as the change, so a
rolled-back change leaves no entry. Views only pass `actor=request.user`; the IP and request ID
come from `AuditContextMiddleware` (the IP honours `DJANGO_NUM_PROXIES` like the throttles).
Keys that look like credentials (`token`, `secret`, `password`, `api_key`, …) are stored as
`[redacted]`, and every string goes through the log redaction rules. The admin is read-only.

| Action | Written by |
| --- | --- |
| `shop.connection_tested` · `shop.disconnected` | `apps.shops.services` (API) |
| `membership.added` · `membership.role_changed` · `membership.removed` | `apps.shops.services` (admin) |
| `variant.minimum_stock_changed` | `update_variant_minimum_stock` (API, admin) |
| `catalog.sync` | `run_manual_sync` (`sync_shopify_products`) |
| `orders.sync` | `run_manual_order_sync` (`sync_shopify_orders`, dashboard, connect) |
| `webhook_event.replayed` | `webhook_events.requeue` (admin, `replay_webhook_events`) |

| `webhook_subscriptions.synced` | `sync_subscriptions` (connect, command) |
| `shop.uninstalled` | `uninstall_shop` (`app/uninstalled` webhook) |
| `inventory.reconciliation_run` | `reconcile_inventory` (manual runs only) |

Notification routing adds its action with V2-18.

## Frontend

React + TanStack Query. JWTs are kept in `sessionStorage`, attached by an axios interceptor,
and refreshed once on a 401 before signing out. The active `shop_id` is added to shop-scoped
requests; switching shops clears cached data. Lists are fetched page by page.
