# Sequence diagrams

UML sequence diagrams for the flows that matter most. Participant names match the code.

1. [Login and token refresh](#1-login-and-token-refresh)
2. [Webhook: receive and process (happy path)](#2-webhook-receive-and-process-happy-path)
3. [Webhook: failure, retry, dead letter, replay](#3-webhook-failure-retry-dead-letter-replay)
4. [Webhook while Redis is down (sweeper)](#4-webhook-while-redis-is-down-sweeper)
5. [products/create and products/update](#5-productscreate-and-productsupdate)
6. [inventory_levels/update](#6-inventory_levelsupdate)
7. [orders/create and orders/updated](#7-orderscreate-and-ordersupdated)
8. [Test connection and first connect](#8-test-connection-and-first-connect)
9. [Shopify API call with retries and token refresh](#9-shopify-api-call-with-retries-and-token-refresh)
10. [Nightly inventory reconciliation](#10-nightly-inventory-reconciliation)
11. [Minimum stock change and low-stock alert](#11-minimum-stock-change-and-low-stock-alert)
12. [app/uninstalled](#12-appuninstalled)
13. [GDPR: customers/redact and shop/redact](#13-gdpr-customersredact-and-shopredact)
14. [Notifications: collect, send, retry](#14-notifications-collect-send-retry)

---

## 1. Login and token refresh

```mermaid
sequenceDiagram
    autonumber
    actor U as User
    participant SPA as React SPA (api.ts)
    participant API as Django /api/auth
    participant T as LoginRateThrottle (per IP)
    participant P as ShopMembershipPermission

    U->>SPA: username + password
    SPA->>API: POST /api/auth/login/
    API->>T: allow? (10/min per client IP, NUM_PROXIES aware)
    alt over the limit
        T-->>SPA: 429 Too Many Requests
    else allowed
        API-->>SPA: {access (60 min), refresh (7 days)}
        SPA->>SPA: store in sessionStorage
    end

    SPA->>API: GET /api/products/variants/?shop_id=1 (Bearer access)
    API->>P: member of active shop 1?
    P-->>API: request.shop = shop 1
    API-->>SPA: 200 page of variants

    Note over SPA,API: later: access token expired
    SPA->>API: GET /api/orders/ (expired token)
    API-->>SPA: 401
    SPA->>API: POST /api/auth/token/refresh/ (30/min per IP)
    API-->>SPA: new access token
    SPA->>API: retry GET /api/orders/ once
    API-->>SPA: 200
    Note over SPA: a second 401 signs the user out
```

## 2. Webhook: receive and process (happy path)

The receiver stores the event and answers in milliseconds; a Celery worker processes it.

```mermaid
sequenceDiagram
    autonumber
    participant S as Shopify
    participant R as shopify_webhook_receiver
    participant DB as PostgreSQL
    participant D as webhook_dispatch.enqueue_event
    participant Q as Redis (queue "webhooks")
    participant W as Celery task<br/>shopify.process_webhook_event
    participant E as webhook_events
    participant K as webhook_worker.run_claimed_event
    participant H as handlers.process_webhook_event

    S->>R: POST /api/shopify/webhooks/<br/>X-Shopify-Hmac-Sha256, Topic, Shop-Domain, Webhook-Id
    R->>R: verify HMAC on raw body (constant time)
    alt bad signature
        R-->>S: 401 (nothing stored)
    end
    R->>R: required headers present? (else 400)
    R->>DB: active Shop by normalized domain? (else 404)
    R->>DB: get_or_create(shop, webhook_id) status=pending
    alt duplicate delivery
        R-->>S: 200 {duplicate: true} (no message sent)
    else new event
        R->>DB: COMMIT
        DB-->>R: on_commit
        R->>D: enqueue_event(id)
        D->>Q: publish (retry=False, never raises)
        R-->>S: 200 {duplicate: false}
    end

    Q->>W: deliver (acks_late, prefetch 1)
    W->>E: claim_event(id)
    E->>DB: SELECT ... FOR UPDATE SKIP LOCKED<br/>due? → status=processing, attempts+1
    alt not due / already claimed / succeeded
        E-->>W: None → return "skipped"
    else claimed
        W->>K: run_claimed_event(event)
        K->>K: bind log context (event_id, shop_id, topic, attempt, correlation_id)
        K->>DB: BEGIN
        K->>H: process_webhook_event(event)
        H->>H: dispatch by topic → handler
        H->>DB: handler writes
        K->>E: mark_succeeded (guarded UPDATE WHERE status='processing')
        K->>DB: COMMIT
        K-->>W: "succeeded"
    end
```

## 3. Webhook: failure, retry, dead letter, replay

```mermaid
sequenceDiagram
    autonumber
    participant W as Celery worker
    participant K as run_claimed_event
    participant H as topic handler
    participant P as retry_policy
    participant E as webhook_events
    participant DB as PostgreSQL
    participant Q as Redis
    participant SE as Sentry
    actor O as Operator

    W->>K: run_claimed_event(event, attempt n)
    K->>DB: BEGIN
    K->>H: handle
    H-->>K: raises error
    K->>DB: ROLLBACK (handler's partial writes undone)
    K->>P: classify(error, attempts)
    alt retryable and attempts < MAX (5)
        P-->>K: retry_at = now + jitter(30s × 2^(n-1)), capped at 1 h
        K->>E: mark_retry(last_error redacted, next_attempt_at)
        K->>Q: send again with eta = next_attempt_at
    else not retryable (ValidationError, NonRetryableWebhookError,<br/>ShopifyPermanentError) or attempts exhausted
        K->>E: mark_dead(last_error)
        K->>SE: capture (tags: event_id, shop_id, topic, attempt, correlation_id)
    end

    Note over O,DB: later, after fixing the cause
    O->>E: replay_webhook_events --id 42<br/>(or admin action, needs replay permission)
    E->>DB: dead → pending, attempts = 0
    E->>DB: AuditLog webhook_event.replayed
    E->>Q: enqueue_event(42) right away
```

## 4. Webhook while Redis is down (sweeper)

```mermaid
sequenceDiagram
    autonumber
    participant S as Shopify
    participant R as Receiver
    participant DB as PostgreSQL
    participant Q as Redis
    participant B as celery_beat
    participant SW as shopify.requeue_due_events
    participant W as Worker

    S->>R: webhook
    R->>DB: store event (pending), COMMIT
    R->>Q: publish (retry=False, 2 s connect timeout)
    Q--xR: connection refused
    R-->>S: 200 anyway (~0.15 s)
    Note over DB: event waits as "pending"

    Note over Q: Redis comes back
    loop every 60 s
        B->>Q: shopify.requeue_due_events
        Q->>SW: run
        SW->>DB: due_event_ids(): pending > 60 s,<br/>retry due > 60 s, processing past lease (max 500)
        SW->>Q: enqueue_event(id) for each
    end
    Q->>W: process_webhook_event(id)
    W->>DB: claim → process → succeeded
    Note over W: duplicate messages are harmless: claim_event skips them
```

## 5. products/create and products/update

```mermaid
sequenceDiagram
    autonumber
    participant H as handle_product_update
    participant DB as PostgreSQL
    participant C as ShopifyClient
    participant PP as product_payloads
    participant PS as ProductSyncService
    participant ST as record_stock_change
    participant AL as evaluate_stock_alerts

    H->>PP: ProductReference from payload (id, updated_at)
    PP-->>H: invalid → InvalidShopifyProductData (→ dead)
    H->>DB: SELECT product FOR UPDATE (by shop + GID)
    alt payload updated_at older than shopify_updated_at
        H-->>H: skipped_stale (no API call)
    else
        H->>C: GraphQL product(id) with variants
        alt product no longer exists in Shopify
            C-->>H: null → skipped (products/delete handles it)
        else
            C-->>H: latest product
            H->>PP: validate → ProductData / VariantData
            H->>PS: ProductSyncService(shop, webhook_event).sync_product_data(data)
            PS->>DB: update_or_create product (restore if soft-deleted)
            loop each variant Shopify lists
                PS->>DB: update_or_create variant
                PS->>ST: record_stock_change(variant, qty, source=webhook, event)
                ST->>DB: lock variant, set quantity, InventoryMovement
                ST->>AL: evaluate (same transaction)
            end
            PS->>DB: soft-delete variants Shopify no longer lists, resolve their alerts
        end
    end
```

`products/delete` instead calls `product_deletion.soft_delete_product`: product and variants
get `is_deleted=True`, the slug becomes `<slug>-deleted-<pk>`, open alerts are resolved.

## 6. inventory_levels/update

```mermaid
sequenceDiagram
    autonumber
    participant H as handle_inventory_update
    participant IS as inventory_sync
    participant DB as PostgreSQL
    participant C as ShopifyClient
    participant ST as record_stock_change

    H->>IS: sync_inventory_level(event)
    IS->>DB: variant by (shop, inventory_item_id) FOR UPDATE
    alt variant deleted, or event older than shopify_inventory_updated_at
        IS-->>H: skipped (no API call)
    else
        IS->>C: GraphQL inventoryItem(id) → total available across locations
        Note right of IS: payload "available" is ONE location,<br/>the ERP stores the TOTAL
        alt item unknown locally
            IS->>DB: match by the variant Shopify returns, backfill item id
        end
        alt unknown everywhere
            IS-->>H: succeeded with warning skipped_unknown_variant
        else
            IS->>ST: record_stock_change(total, source=webhook, event)
            IS->>DB: shopify_inventory_updated_at = event time
        end
    end
```

## 7. orders/create and orders/updated

```mermaid
sequenceDiagram
    autonumber
    participant H as handle_order_change
    participant P as order_from_webhook
    participant OS as OrderSyncService(shop)
    participant DB as PostgreSQL

    H->>P: payload (the complete order, no API call)
    P-->>H: OrderData (validated)
    H->>OS: sync_order_data(data)
    OS->>DB: BEGIN, get_or_create Order (row locked)
    alt older than shopify_updated_at, or order deleted
        OS-->>H: skipped_stale / skipped_deleted
    else created or updated
        OS->>DB: states, total, dates (e-mail not on anonymised orders)
        OS->>DB: items by shopify_line_item_id: add, change quantity, remove<br/>SKU/title/price snapshots are written once
    end
    OS->>DB: COMMIT
    Note over OS: stock is NOT decremented locally:<br/>Shopify already did, an inventory webhook follows
```

The full sync (`sync_orders`: connect, nightly, "Sync orders now") reads orders page by page
through GraphQL (`order_from_graphql`) and stores them through the same `sync_order_data`.

## 8. Test connection and first connect

```mermaid
sequenceDiagram
    autonumber
    actor A as Owner / admin
    participant V as POST /api/shopify/test-connection/
    participant SS as shops.services.check_shop_connection
    participant C as ShopifyClient
    participant S as Shopify
    participant WS as webhook_subscriptions.sync_subscriptions
    participant AU as audit.record
    participant DB as PostgreSQL

    A->>V: Test connection (ShopWritePermission)
    V->>SS: check_shop_connection(shop, actor)
    SS->>C: test_connection()
    C->>S: POST /admin/oauth/access_token (client_credentials)
    S-->>C: access_token, expires_in
    C->>DB: store token encrypted (Fernet), lock Shop row
    C->>S: GraphQL { shop { name ... } }
    alt error
        SS->>DB: status=error, last_error, last_checked_at
        SS->>AU: shop.connection_tested (failed)
        V-->>A: 502 generic message
    else ok
        SS->>DB: status=connected, last_checked_at
        SS->>AU: shop.connection_tested
        opt status was not connected before
            SS->>WS: sync_subscriptions(shop) (best effort)
            WS->>S: list webhookSubscriptions (paginated)
            WS->>S: create missing / update wrong URL / delete stale
            WS->>DB: WebhookSubscription rows
            WS->>AU: webhook_subscriptions.synced
            SS->>SS: queue catalog sync and order sync
        end
        V-->>A: 200 shop info
    end
```

## 9. Shopify API call with retries and token refresh

```mermaid
sequenceDiagram
    autonumber
    participant Svc as Any service
    participant C as ShopifyClient.graphql
    participant S as Shopify

    Svc->>C: graphql(query)
    C->>C: wait if last throttleStatus budget < last cost
    loop up to SHOPIFY_HTTP_MAX_RETRIES (3)
        C->>S: POST graphql.json (connect 5 s / read 30 s)
        alt timeout / connection error / 5xx / 429
            S-->>C: error (Retry-After?)
            C->>C: sleep backoff or Retry-After<br/>(if > 10 s: give up → ShopifyRetryableError)
        else 401
            S-->>C: 401
            C->>C: get_access_token(rejected_token) once (Shop row locked)
        else 200 with errors THROTTLED
            C->>C: wait until cost budget restored, retry
        else 200 with other errors / userErrors
            C-->>Svc: ShopifyPermanentError (→ event dead)
        else 200 ok
            S-->>C: data + extensions.cost.throttleStatus
            C-->>Svc: data
        end
    end
    C-->>Svc: ShopifyRetryableError (→ event retry with backoff)
```

## 10. Nightly inventory reconciliation

```mermaid
sequenceDiagram
    autonumber
    participant B as celery_beat (02:30 UTC)
    participant T as shopify.reconcile_inventory_all
    participant TS as shopify.reconcile_inventory_shop (queue sync)
    participant RC as reconciliation.reconcile_inventory
    participant C as ShopifyClient
    participant ST as record_stock_change
    participant DB as PostgreSQL

    B->>T: run
    T->>TS: one task per active, connected shop
    TS->>RC: reconcile_inventory(shop, trigger=scheduled)
    RC->>DB: ReconciliationRun(status=running, started_at)
    loop pages of productVariants (100 each)
        RC->>C: GraphQL page
        C-->>RC: variants + inventory totals (read_at)
        loop each variant
            alt quantity differs and no movement after read_at
                RC->>ST: record_stock_change(source=reconciliation)
            else movement newer than the page
                RC->>RC: skipped_recent (the webhook was faster)
            end
        end
    end
    alt complete listing, not empty
        RC->>DB: soft-delete products/variants Shopify no longer has<br/>(only rows untouched since started_at)
    else failure halfway or empty listing
        RC->>RC: keep fixes, delete nothing
    end
    RC->>DB: finish run: counts, duration, error,<br/>attention_reason if fixes ≥ 25 or 3 failures in a row
```

## 11. Minimum stock change and low-stock alert

```mermaid
sequenceDiagram
    autonumber
    actor A as Owner / admin
    participant V as PATCH /api/products/variants/{id}/minimum-stock/
    participant PS as update_variant_minimum_stock
    participant AL as alerts.evaluate_stock_alerts
    participant AU as audit.record
    participant DB as PostgreSQL

    A->>V: {"minimum_stock": 50}
    V->>PS: update(variant, 50, actor)
    PS->>DB: BEGIN, SELECT variant FOR UPDATE (.alive() only)
    PS->>DB: save minimum_stock
    PS->>AL: evaluate(variant)
    alt quantity ≤ 0
        AL->>DB: resolve active low_stock, open out_of_stock
    else quantity < minimum
        AL->>DB: open low_stock (partial unique: one active per kind)
    else quantity ≥ minimum or minimum removed
        AL->>DB: resolve active alerts
    end
    PS->>AU: variant.minimum_stock_changed (before/after)
    PS->>DB: COMMIT
    V-->>A: 200 variant with stock_status
    Note over AL: V2-18 will read pending_open_notifications()<br/>and call mark_alert_notified()
```

## 12. app/uninstalled

```mermaid
sequenceDiagram
    autonumber
    participant S as Shopify
    participant H as handle_app_uninstalled
    participant SS as shops.services.uninstall_shop
    participant WS as webhook_subscriptions.mark_uninstalled
    participant DB as PostgreSQL

    S->>H: app/uninstalled (via receiver + worker)
    H->>SS: uninstall_shop(shop)
    SS->>DB: lock Shop: is_active=false, token cleared,<br/>status=disconnected, last_error
    SS->>WS: subscriptions → missing
    SS->>DB: AuditLog shop.uninstalled
    Note over S,DB: receiver now answers 404 for this shop,<br/>its queued non-GDPR events go dead (non-retryable).<br/>Reconnect: reactivate in admin + test connection.
```

## 13. GDPR: customers/redact and shop/redact

```mermaid
sequenceDiagram
    autonumber
    participant S as Shopify
    participant H as privacy handlers
    participant DB as PostgreSQL

    S->>H: customers/redact {customer.id, email, orders_to_redact}
    H->>DB: orders of this shop (listed IDs + matching email)
    H->>DB: customer_email = "", customer_anonymized_at = now (lines kept)
    H->>DB: scrub stored orders/* payloads
    H->>DB: remove email/phone from this request's own payload
    H->>DB: ShopifyPrivacyRequest(kind=customers/redact, completed, orders_affected)

    S->>H: shop/redact (≈ 48 h after uninstall)
    alt shop still active
        H->>DB: ShopifyPrivacyRequest(status=refused)
    else inactive
        H->>DB: detach this event from the shop
        H->>DB: DELETE Shop → cascade products, variants, orders,<br/>events, movements, memberships
        H->>DB: ShopifyPrivacyRequest(kind=shop/redact, completed)
    end
```

## 14. Notifications: collect, send, retry

```mermaid
sequenceDiagram
    autonumber
    participant B as celery_beat (every 60 s)
    participant D as notifications.dispatch_due
    participant AL as inventory.alerts (outbox)
    participant N as notifications.services.notify
    participant DB as PostgreSQL
    participant Q as Redis (queue notifications)
    participant T as notifications.send_notification
    participant SL as SlackNotifier
    participant EM as EmailNotifier

    B->>D: run
    D->>AL: pending_open_notifications()
    loop each alert
        D->>DB: BEGIN
        D->>AL: mark_alert_notified (guarded, once)
        D->>N: notify(stock_alert.opened, dedupe stock_alert:<id>:opened)
        N->>N: resolve_channels (route / defaults, e-mail ≥ min severity, configured only)
        N->>DB: Notification per channel (get_or_create on channel + dedupe_key)
        D->>DB: COMMIT
        DB-->>Q: on_commit: send_notification(id) (retry=False)
    end
    D->>DB: reconciliation runs with attention_reason, notified_at NULL (same pattern)
    D->>Q: re-send pending rows that lost their message

    Q->>T: send_notification(id)
    T->>DB: claim: FOR UPDATE SKIP LOCKED, pending and due → attempts+1, lease
    alt channel slack
        T->>SL: send
        SL-->>T: ok / RetryableNotifierError / PermanentNotifierError
    else channel email
        T->>EM: send → owners + admins of THIS shop (BCC)
        EM-->>T: recipients / NoRecipients / error
    end
    alt ok
        T->>DB: sent, sent_at, recipients
    else retryable and attempts < max
        T->>DB: next_attempt_at = backoff, last_error (redacted)
        T->>Q: send_notification(id) with eta
    else permanent or out of attempts
        T->>DB: failed
    end
```
