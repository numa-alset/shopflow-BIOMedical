# V2 roadmap and status

Source of truth for tasks: ClickUp list **ShopFlow BIOMedical V2 – Kanban**.
This file records what each task delivered, what the staging review found, and the
recommended order for the rest.

## Status

| Task | Status | Notes |
| --- | --- | --- |
| V2-01 Refactor project structure and settings | Done | base/development/production settings, app folders |
| V2-02 Harden API security and production config | Done (needs review) | completed in the staging review batch, see below |
| V2-03 Shop model and credential management | Done (needs review) | added health state, disconnect, missing migration |
| V2-04 Scope data and uniqueness by shop | Done (needs review) | selectors and order sync now require a shop |
| V2-05 … V2-25 | To do | order below |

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

## Recommended order for remaining tasks

Ordered by risk removed per unit of work, respecting dependencies.

### Batch 2 — webhook reliability (highest production risk today)

- **V2-11 Webhook event state machine**: replace `processed: bool` with
  `pending → processing → succeeded | failed → dead`. Add `attempts`, `next_attempt_at`, `last_error`.
- **V2-12 Idempotent, concurrency-safe processing**: claim events with
  `select_for_update(skip_locked=True)` so two workers never process the same event.
- **V2-13 Retry policy + dead letter**: exponential backoff with jitter, max attempts, then `dead`.
  Today a poison event (e.g. `products/delete`, which raises `NotImplementedError`) is retried every 5 seconds forever.
- **V2-24 Shopify API resilience**: retry 429/5xx with `Retry-After`, read GraphQL cost/throttle
  extensions, separate connect/read timeouts, never retry on 4xx.

### Batch 3 — correct domain behaviour

- **V2-05** separate create/update handlers · **V2-06** product deletion (soft-delete; order history keeps snapshots) ·
  **V2-07** `inventory_levels/update` updates one variant by `inventory_item_id` instead of resyncing everything ·
  **V2-10** inventory movement history · **V2-08** minimum stock as a Shopify metafield (decide who owns it) ·
  **V2-22** order lifecycle (paid/cancelled/fulfilled/updated topics).

### Batch 4 — async infrastructure

- **V2-14** Celery + Redis · **V2-15** dispatch webhook processing as tasks (keep the DB row as the outbox) ·
  **V2-16** manage webhook subscriptions (diff, delete stale, per-shop) · **V2-23** scheduled reconciliation.

### Batch 5 — operations

- **V2-17** structured JSON logging with request/event IDs · **V2-09** low-stock alert lifecycle ·
  **V2-18** notification adapters · **V2-19** event APIs · **V2-20** audit trail ·
  **V2-21** metrics/tracing · **V2-25** CI (GitHub Actions: tests, migrations check, frontend build).

## Known limitations

- `products/delete` raises `NotImplementedError`; the event is retried every cycle (V2-06, V2-13).
- `inventory_levels/update` triggers a full catalog sync per event (V2-07).
- No backoff/dead-letter for failed events; multiple workers could process the same event (V2-11–13).
- Variants deleted in Shopify are not removed locally until V2-06/V2-23.
- Webhook HMAC uses the single app secret, which assumes one Shopify app for all shops.
- Unknown-shop webhooks return 404, so Shopify retries them; consider 200 + log once shops can be uninstalled.
- JWTs are in `sessionStorage`; for a public deployment prefer httpOnly cookies.
