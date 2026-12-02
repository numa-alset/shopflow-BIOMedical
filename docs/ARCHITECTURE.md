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

## Shopify integration

**Auth.** Client-credentials grant per shop. The token and expiry are stored on the `Shop`,
encrypted with Fernet using `SHOPIFY_TOKEN_ENCRYPTION_KEY` (deliberately separate from
`DJANGO_SECRET_KEY` so rotating one doesn't break the other). Tokens are reused until
60 seconds before expiry, and are excluded from admin and API output.

**Reads.** GraphQL Admin API, cursor-paginated for products (50/page) and variants
(100/page, with a follow-up query when a product has more). HTTP errors, invalid JSON,
and GraphQL `errors` are all converted to `ShopifyAPIError`.

**Webhooks: receive fast, process later.**

```text
Shopify ──POST──> /api/shopify/webhooks/
                   1. verify HMAC on the raw body (constant-time compare) ── 401 if bad
                   2. require topic / shop domain / webhook id headers ──── 400 if missing
                   3. resolve the active Shop by normalized domain ──────── 404 if unknown
                   4. get_or_create(shop, webhook_id) ───────────────────── 200 {duplicate: true|false}

process_shopify_webhooks (worker)
                   picks due events oldest first → mark processing → topic handler
                   → succeeded, or retry after SHOPIFY_WEBHOOK_RETRY_DELAY_SECONDS
```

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
- Not yet: backoff, attempt limits, dead-lettering (V2-13), and safe claiming
  across workers (V2-12).

Storing first means a slow Shopify API or a bug in a handler never makes the webhook
endpoint slow or failing, and Shopify's retries can't create duplicates.

## Data consistency

- **Duplicate orders**: unique constraint `(shop, shopify_order_id)` + `get_or_create`
  (which handles a concurrent insert by re-reading) + a transaction around order and items.
  A replayed order returns the existing row and creates no items.
- **Duplicate webhooks**: unique `(shop, webhook_id)`.
- **Sync**: `update_or_create` keyed by Shopify GID inside one transaction per product;
  a bad variant rolls back that product only.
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
| Handler failure | event → `retry` with `last_error`, due again after `SHOPIFY_WEBHOOK_RETRY_DELAY_SECONDS` (default 60) |
| Invalid payload values | `ValidationError` before anything is written |

Generic messages are returned to API clients; details go to logs.

## Security

- JWT auth everywhere except login/refresh and the HMAC-protected webhook.
- Role-based permissions per shop: staff read, owner/admin write.
- Registration is restricted to Django staff.
- Throttling (anon 20/h, user 1000/h).
- Production refuses to start without secrets, explicit hosts, Postgres, and the token key; enables
  HTTPS redirect, secure cookies, HSTS, and optionally trusts a proxy's `X-Forwarded-Proto`.
- No secrets in code; `.env` is git-ignored.

## Frontend

React + TanStack Query. JWTs are kept in `sessionStorage`, attached by an axios interceptor,
and refreshed once on a 401 before signing out. The active `shop_id` is added to shop-scoped
requests; switching shops clears cached data. Lists are fetched page by page.
