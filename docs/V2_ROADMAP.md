# V2 roadmap and status

Source of truth for tasks: ClickUp list **ShopFlow BIOMedical V2 – Kanban**.
This file records what each task delivered, what the staging review found, and the
recommended order for the rest.

## Status

| Task | Status | Notes |
| --- | --- | --- |
| V2-01 Refactor project structure and settings | Done | base/development/production settings, app folders |
| V2-02 Harden API security and production config | Testing | merged to staging in af09d24 |
| V2-03 Shop model and credential management | Testing | merged to staging in af09d24 |
| V2-04 Scope data and uniqueness by shop | Testing | merged to staging; nullable `shop` FK accepted (empty DB) |
| V2-25 CI pipeline | Testing | PR #1 |
| V2-26 Rate limiting behind a proxy | Testing | PR #2 (fixes X-Forwarded-For throttle bypass) |
| V2-34 Shop connection model | Testing | PR #3, ADR 0001: client credentials, own stores |
| V2-11 Webhook event state machine | Testing | PR #5 (merged): status lifecycle, guarded transitions, admin |
| V2-12 Idempotent, concurrency-safe processing | Testing | PR #6 (merged): SKIP LOCKED claiming, lease reclaim, transaction per event, out-of-order guard |
| V2-13 Retry policy and dead letters | Testing | PR #8 (merged): backoff with jitter, max 5 attempts, non-retryable → dead, replay command + admin action |
| V2-24 Shopify API resilience | Testing | PR #9 (merged): retries for 429/5xx/timeouts, GraphQL throttling, typed errors, 401 refresh, locked token refresh |
| V2-05 Separate product create/update handlers | Testing | PR #10 (merged): validated ProductData, per-topic handlers, stale skip before API call |
| V2-06 Product deletion and recovery | Testing | PR #11 (merged): soft delete with `is_deleted`/`deleted_at`, handle freed, restore on re-sync, `.alive()` read paths |
| V2-10 Inventory movement history | Testing | PR #12 (merged): `record_stock_change` is the only stock writer; append-only `InventoryMovement` with source + webhook event |
| V2-07 Targeted inventory-level sync | Testing | PR #13 (merged): one variant per event, total across locations from Shopify, stale/deleted skipped without API call |
| V2-17 Structured logging | Testing | PR #14 (merged): JSON/console formatters, request IDs, worker event context, redaction incl. customer emails |
| V2-28 Sentry error tracking | In review | off without DSN, privacy-first data collection, redacted events, dead events reported with tags, `sentry_test` |
| V2-29 Customer data privacy and compliance webhooks | In review | `docs/PRIVACY.md`, retention command, data request export, customer and shop redaction |
| V2-27 Docker, gunicorn, health checks | In review | multi-stage non-root image, compose with release step, `/healthz` `/readyz`, WhiteNoise, CI image smoke test |
| V2-20 Audit trail | In review | `AuditLog` + `audit.record()`; shop test/disconnect, memberships, minimum stock, manual sync, replay; secrets masked; read-only admin |
| V2-16 Webhook subscriptions | In review | `WebhookSubscription` + `sync_subscriptions` (create/fix URL/delete stale), on connect + command, `app/uninstalled`. Daily Beat job wired in V2-14 |
| V2-23 Inventory reconciliation | In review | `reconcile_inventory` + `ReconciliationRun`, fixes via `record_stock_change`, soft-deletes after a full listing, `attention_reason`, command. Nightly Beat job wired in V2-14. notification sent by V2-18 |
| V2-09 Low-stock alerts | In review | `InventoryAlert` lifecycle inside `record_stock_change` and minimum-stock changes, one active per (variant, kind), resolved on soft delete, outbox helpers, `refresh_stock_alerts`. messages sent by V2-18 |
| V2-14 Celery, Redis and Beat | In review | four queues routed by task name, at-least-once settings with tested limits, Beat schedule in code (reconciliation 02:30, subscriptions 03:15 UTC), compose `redis` / `celery_worker` / `celery_beat`, Sentry Celery integration, eager tests |
| V2-15 Async webhook dispatch | In review | receiver enqueues on commit (`retry=False`, never fails the request), task claims first (duplicates skip), retries via V2-13 `next_attempt_at` + `eta`, sweeper every 60 s, replay enqueues, polling command kept as fallback |
| V2-35 Developer docs and runbooks | Done | PR #25 (merged): `docs/README.md`, architecture + UML, guides, per-task pages, dev `.env` templates |
| V2-18 Notifications (Slack + e-mail) | In review | `Notification` outbox + `NotificationRoute`, Slack (webhook/bot) and e-mail adapters, async sending with claim/backoff/max attempts, Beat collector for alert + reconciliation outboxes, dead events, connection errors, uninstall; resend + routing audited |
| V2-19 Management APIs | In review | `/api/manage/`: events (filters, stats, dead view, replay single/bulk), notifications (resend, routing), subscriptions (health, sync), alerts + minimum stock, reconciliation (history, run now), shop status, audit log; role matrix; OpenAPI at `/api/schema/` + `/api/docs/` |
| V2-21 Monitoring, metrics, tracing | In review | Prometheus `/metrics` (web) + worker endpoint, counters/histograms for webhooks, Shopify API, notifications, state gauges from DB/Redis (dead count, queue depth), OpenTelemetry (opt-in) with correlation IDs, Grafana dashboard + 8 alert rules, compose `monitoring` profile |
| V2-36 Frontend management dashboard | In review | pages for webhook events (stats, filters, drawer, replay one/selected/all dead), stock alerts + inline minimum stock, notifications + routing rules, reconciliation (history, run now), shop connection + subscriptions (test, disconnect, sync), audit log; overview health row and nav badges; read-only for staff; OpenAPI-generated types with a CI contract check + build |
| V2-37 Pre-deploy fixes | In review | negative stock accepted (oversold alert, tracked/policy), resilient + nightly catalog sync, sync on connect + "Sync now", race fix product vs inventory events, add stores from the dashboard, `check_shop_scoping`, Oracle deployment guide |
| V2-22 Orders mirror Shopify | In review | `orders/updated` + `orders/delete`, Shopify states and dates on orders, full sync on connect / nightly / on demand, view-only admin |
| Everything else | V3 | V2-08, V2-30, V2-31 (rest), V2-32, V2-33 |

## Staging review (batch 1)

### Blocking bugs fixed

1. **Missing migration** for `Shop.shopify_access_token / token_expires_at / connection_status`.
   Any request touching `Shop` failed with "no such column" on a fresh database.
2. **Test suite could not run**: `apps/shopify/tests.py` and the `apps/shopify/tests/` package
   collided (`ImportError: 'tests' module incorrectly imported`). Moved to
   `tests/test_webhook_receiver.py`.
3. **Broken test**: `self.connection` doesn't exist on `TestCase`; now uses `django.db.connection`.
4. **Dashboard unusable after V2-02**: the API now requires JWT, but the frontend never logged in
   or sent a token, so every page returned 401. Added a login page, token refresh, shop selector,
   and `shop_id` handling.
5. **Webhooks lost for shops saved without `.myshopify.com`**: the client accepted `store`, but the
   webhook lookup compared against the full header domain. Domains are now normalized on save,
   with a data migration for existing rows.

### Security / correctness fixes

- `SHOPIFY_TOKEN_ENCRYPTION_KEY` no longer falls back to `DJANGO_SECRET_KEY` (that made dev
  silently break and tied token readability to secret rotation). Required in production.
- Product API is now read-only (it allowed creating local products, contradicting "Shopify is the source of truth").
- Pagination added (`page_size` ≤ 200); search/ordering now actually work (the old
  `filterset_fields` needed django-filter, which isn't installed).
- Selectors were global (cross-shop leak if used); all now take a `shop`.
- `OrderSyncService` refused to require a shop; `shop=None` created unscoped orders.
- Connection errors no longer echo internal exception text to clients.
- Production: HSTS, optional proxy SSL header, CSRF trusted origins.
- `processed_at` is now set on processed webhook events.
- `.env` is loaded automatically; `.env.example` no longer contains a real ngrok host.

### Added

- `Shop.shopify_connection_status` gains `error`, plus `shopify_last_checked_at` and `shopify_last_error`.
- `apps/shops/services.py`: `check_shop_connection`, `disconnect_shop`; `POST /api/shopify/disconnect/`.
- `seed_demo_data` command (assignment sample data, idempotent, reuses the real sync service).
- 17 new tests (71 → 88).

## Plan for remaining tasks (board restructured 1 Dec 2026)

Every task in ClickUp now has its own acceptance criteria and dependencies.
Batches run top to bottom; tasks inside a batch are listed in working order.

| Batch | Tasks | Why this order |
| --- | --- | --- |
| **b1 foundation** | V2-25 CI · V2-26 rate limiting behind a proxy · V2-34 shop connection model (ADR) | CI stops broken merges; the proxy throttle can lock out every login; V2-34 decides V2-16/V2-29 |
| **b2 webhooks** | V2-11 state machine · V2-12 idempotency/concurrency · V2-13 retry + dead letter · V2-24 Shopify API resilience | Biggest production risk: poison events loop forever, no backoff, no claiming |
| **b3 deploy** | V2-27 Docker/gunicorn/health checks · V2-17 structured logging · V2-28 Sentry · V2-30 backups + restore | A real runtime you can observe and recover |
| **b4 domain** | V2-10 inventory movements · V2-05 product create/update · V2-06 soft delete · V2-07 targeted inventory sync · V2-29 GDPR + compliance webhooks · V2-22 order lifecycle | Correct business behaviour; V2-10 first because V2-07/09/23 write through it |
| **b5 async** *(Celery/Redis written by hand)* | V2-14 Celery + Redis + Beat · V2-15 async dispatch (DB row as outbox) · V2-16 webhook subscriptions + `app/uninstalled` · V2-23 reconciliation · V2-31 retention/cleanup | Needs the state machine from b2; Beat drives V2-16/23/31 |
| **b6 security** | V2-32 encryption key rotation · V2-33 JWT rotation/blacklist/logout · V2-20 audit trail | V2-20 before V2-19 so management actions are audited |
| **b7 ops** | V2-18 notifications (Slack + admin email) · V2-09 low-stock alerts · V2-19 management APIs · V2-21 metrics/tracing · V2-35 docs + runbooks | Features on top of everything above |
| **b8 frontend** | V2-36 frontend management dashboard | Built on V2-19 once the backend V2 was done |
| **later** | V2-08 minimum-stock metafield (archived; `ProductVariant.minimum_stock` stays local) | |

## Known limitations

- Inventory is stored as one total per variant, not per location (V2-07 reads the total from Shopify).
- Stores must belong to the Shopify organization of the app (client credentials, ADR 0001).
  Stores of other organizations need OAuth (option B) and per-shop credentials.
- `shop` foreign keys are still nullable (legacy rows before V2-04). Every writer sets a shop;
  `check_shop_scoping` fails if a row without one appears. Making them NOT NULL is V3.
- Products deleted in Shopify while a `products/delete` webhook was missed stay alive locally until the next reconciliation run (V2-23).
- Webhook HMAC uses the single app secret, which assumes one Shopify app for all shops (accepted in ADR 0001).
- Unknown or uninstalled-shop webhooks return 404, so Shopify retries them for a while; consider 200 + log.
- JWTs are in `sessionStorage`; for a public deployment prefer httpOnly cookies.
