# Changelog

## [Unreleased] – staging

### Added (V2-38)
- Continuous deployment: a green push to `staging` is built by GitHub Actions and released on the
  EC2 server (database dump, migrations, health check, automatic rollback). `docs/guides/deploy-ec2.md`.

### Changed (V2-22, orders mirror Shopify like products)
- Orders are kept current through `orders/updated` and `orders/delete`, not only imported by
  `orders/create`: payment, fulfillment, cancellation, line items and total follow Shopify.
  Older deliveries never overwrite newer data, and redacted customer data never comes back.
- `status` is derived from Shopify's payment and fulfillment states. New order fields: `name`
  (#1001), `financial_status`, `fulfillment_status`, `cancelled_at`, `shopify_created_at`,
  `shopify_updated_at`. Lists, the revenue chart and GDPR retention use Shopify's order date.
- Orders and order items are view-only in the Django admin (no add, change or delete).

### Added (V2-22)
- Full order sync: after every (re)connection (first import), nightly at 02:10 UTC, "Sync orders
  now" / `POST /api/manage/shop/sync-orders/`, and `sync_shopify_orders --shop-id N`; audited as
  `orders.sync`.
- Line items of products that are not in the catalog yet are linked after the next catalog sync.

### Fixed (V2-37, before the first deployment)
- Negative (oversold) stock sent every `products/update` of that product to `dead` and stopped
  the catalog sync; it is now stored like any other quantity.
- One product with unusable data no longer aborts the whole catalog sync (skipped and counted).
- Products whose webhooks were missed were never imported (reconciliation only counted them):
  nightly catalog sync at 01:45 UTC, plus a sync after every (re)connection.
- A `products/update` could overwrite newer stock written by `inventory_levels/update`.
- Docker Compose always runs production settings, even with a development `.env`.

### Added (V2-37)
- `oversold` stock status and alert (always on for tracked variants, minimum or not);
  `not_tracked` status; `inventory_tracked` / `inventory_policy` on variants.
- Add stores from the dashboard / `POST /api/shops/` (staff), `GET /api/shops/me/`,
  "Sync catalog now" / `POST /api/manage/shop/sync-catalog/`, `check_shop_scoping` command.
- Oracle Cloud deployment guide, `deploy/env.production.example`, `deploy/Caddyfile.example`,
  `deploy/backup.sh`.

### Fixed
- Missing `shops` migration for token and connection fields.
- Test discovery crash caused by `apps/shopify/tests.py` next to `apps/shopify/tests/`.
- Dashboard returned 401 everywhere after API auth was enforced; added login and token refresh.
- Webhooks for shops stored without `.myshopify.com` were rejected with 404.

### Changed
- `process_shopify_webhooks` is a fallback now; Docker Compose no longer runs it.
- `register_shopify_webhooks` is now a deprecated alias of `sync_webhook_subscriptions`.
- Shop domains are normalized to `<store>.myshopify.com` (with data migration).
- Token encryption key is independent of `DJANGO_SECRET_KEY` and required in production.
- Product endpoints are read-only.
- List endpoints are paginated; search and ordering enabled.
- Product selectors and `OrderSyncService` require a shop.
- Connection-test errors return generic messages.

### Removed
- Empty placeholder app `apps.events` (replaced by `apps.management`, V2-19).

### Added
- Management dashboard (V2-36): Operations pages for webhook events (stats, filters, detail,
  replay one / selected / all dead), stock alerts with inline minimum stock, notifications and
  routing rules, reconciliation history and run now, shop connection with webhook
  subscriptions (test, disconnect, sync) and the audit log; overview health row, navigation
  badges, read-only mode for staff. API types generated from the OpenAPI schema; new CI job
  checks the schema/types are current and builds the frontend.
- Monitoring (V2-21): Prometheus metrics at `/metrics` (webhooks received/processed,
  processing time, Shopify requests/latency/throttling, notifications, plus state gauges for
  events, notifications and Celery queue depth) and a worker metrics endpoint; opt-in
  OpenTelemetry tracing (Django, Celery, requests) with correlation IDs; Grafana dashboard,
  Prometheus alert rules and a `monitoring` Compose profile in `deploy/monitoring/`.
- Management API (V2-19) under `/api/manage/`: webhook events (filters, stats, dead-letter
  view, single and bulk replay), notifications (resend, routing), webhook subscriptions
  (health, sync now), alerts and minimum stock, reconciliation (history, run now), shop
  status, audit log. Reads for members, writes for owners/admins, all audited. OpenAPI
  schema at `/api/schema/` and Swagger UI at `/api/docs/` (drf-spectacular).
- Notifications (V2-18): `apps.notifications` with a `Notification` outbox and per-shop
  `NotificationRoute`; Slack (incoming webhook or bot token) and e-mail (shop owners/admins)
  adapters; async sending on the `notifications` queue with claim, backoff, max attempts and
  a 60 s Beat collector; events for stock alerts, dead webhook events, connection errors,
  uninstalls and reconciliation runs that need attention; resend and routing changes audited.
- Celery Beat runs the GDPR customer data retention daily at 04:00 UTC
  (`shopify.apply_customer_data_retention`); no cron needed.
- Documentation set (V2-35): `docs/README.md` index; architecture overview (C4 context, containers,
  components, deployment), ER + UML class diagrams, 13 sequence diagrams, 8 state machines;
  guides for local development, testing, deployment and configuration; one page per finished
  V2 task in `docs/tasks/`; `.env.development` and `.env.docker.development` templates.
- Asynchronous webhook processing (V2-15): the receiver sends a Celery message after commit;
  the task claims the event first, so duplicates are harmless; retries are scheduled for V2-13's
  `next_attempt_at`; a sweeper re-sends lost messages every minute.
- Celery with Redis (V2-14): queues `webhooks`, `sync`, `notifications`, `default`;
  at-least-once settings; Beat runs inventory reconciliation (02:30 UTC, one task per shop) and
  the webhook subscription sync (03:15 UTC); `redis`, `celery_worker` and `celery_beat` in
  Docker Compose; Sentry reports task errors.
- Low-stock alerts (V2-09): `InventoryAlert` opens and resolves with every stock and
  minimum-stock change (opt-in via `minimum_stock`), one active per variant and kind;
  notification outbox helpers for V2-18; `manage.py refresh_stock_alerts`.
- Inventory reconciliation (V2-23): `reconcile_inventory` compares stock with Shopify, fixes
  drift through the stock history, soft-deletes what Shopify no longer has, stores a
  `ReconciliationRun`; `manage.py reconcile_inventory`.
- Webhook subscription management (V2-16): `WebhookSubscription`, `sync_subscriptions`
  (creates missing, fixes wrong URLs, deletes stale), runs on first connect and via
  `sync_webhook_subscriptions`; `app/uninstalled` deactivates and disconnects the shop.
- Audit trail (V2-20): append-only `AuditLog` written by services for shop connection tests,
  disconnects, membership changes, minimum-stock changes, manual catalog syncs and webhook
  replays. Secrets are masked; the admin is read-only.
- Shop connection health (`error` status, last checked, last error) and `POST /api/shopify/disconnect/`.
- `seed_demo_data` management command.
- Production HSTS, proxy SSL header, CSRF trusted origins settings.
- `python-dotenv` support.
- Docs: architecture, V2 roadmap.

## V2-01 … V2-04
- Settings split, security hardening, Shop model with encrypted credentials, shop-scoped data.

## V1 (main)
- Assignment submission: Shopify sync, minimum stock, low-stock views, order webhooks, tests, React dashboard.
