# State machines

UML state diagrams for every model that has a lifecycle.

## Webhook event (`ShopifyWebhookEvent.status`, V2-11 / V2-12 / V2-13 / V2-15)

Only `apps/shopify/services/webhook_events.py` changes the status, with a guarded
`UPDATE … WHERE status = <expected>`. An illegal transition raises `InvalidTransition`;
a row another worker already changed raises `StaleEventState`.

```mermaid
stateDiagram-v2
    [*] --> pending : receiver stores new delivery<br/>(unique shop + webhook_id)

    pending --> processing : claim_event / claim_due_events<br/>FOR UPDATE SKIP LOCKED<br/>attempts += 1, started_at

    processing --> succeeded : handler + mark_succeeded<br/>in ONE transaction
    processing --> retry : retryable error and attempts < MAX (5)<br/>next_attempt_at = backoff with jitter
    processing --> dead : not retryable<br/>(ValidationError, NonRetryableWebhookError,<br/>ShopifyPermanentError) or attempts exhausted
    processing --> processing : lease expired (600 s, crashed worker)<br/>reclaimed, attempt counts
    processing --> dead : lease expired and no attempts left

    retry --> processing : next_attempt_at reached<br/>(Celery eta or sweeper)

    dead --> pending : replay (admin action / replay_webhook_events)<br/>attempts reset, audited

    succeeded --> [*]
```

| Status | Who moves it on | Visible where |
| --- | --- | --- |
| `pending` | Celery task (message sent on commit), sweeper after 60 s | admin filter |
| `processing` | the worker that holds it; another worker after the lease | admin, logs with `correlation_id` |
| `retry` | Celery message with `eta`, sweeper | admin, `last_error` |
| `dead` | a human (replay) | admin, Sentry issue |
| `succeeded` | — (terminal) | admin, `processed_at` |

## Shop connection (`Shop.shopify_connection_status`, V2-03 / V2-16)

```mermaid
stateDiagram-v2
    [*] --> disconnected : shop created in admin

    disconnected --> connected : test connection OK<br/>(first time: sync webhook subscriptions)
    disconnected --> error : test connection failed
    error --> connected : test connection OK
    connected --> error : test connection / API call failed<br/>(last_error recorded)
    connected --> disconnected : POST /api/shopify/disconnect/<br/>(token cleared, audited)
    error --> disconnected : disconnect
    connected --> disconnected : app/uninstalled webhook<br/>is_active = false, token cleared
```

`is_active` is a separate switch: an inactive shop's webhooks get 404 (except the GDPR topics),
and only inactive shops can be erased by `shop/redact`.

## Inventory alert (`InventoryAlert`, V2-09)

One active alert per (variant, kind) is enforced by a partial unique constraint. Evaluation
runs inside `record_stock_change` and `update_variant_minimum_stock`, so it commits or rolls
back with the stock change.

```mermaid
stateDiagram-v2
    state "no active alert" as none
    state "low_stock: active" as low
    state "out_of_stock: active" as out

    [*] --> none
    none --> low : 0 < qty < minimum_stock
    none --> out : qty ≤ 0 and minimum_stock set
    low --> out : qty drops to ≤ 0<br/>(low resolved, out opened)
    out --> low : 0 < qty < minimum<br/>(out resolved, low opened)
    low --> none : qty ≥ minimum, minimum removed,<br/>or variant soft-deleted (resolved)
    out --> none : qty ≥ minimum, minimum removed,<br/>or variant soft-deleted (resolved)
```

Notification outbox (for V2-18): an alert with `notified_at IS NULL` still needs its "opened"
message; a resolved alert with `resolution_notified_at IS NULL` still needs its "resolved"
message. `mark_alert_notified` sets them with a guarded update (at most once).

## Variant stock status (derived, never stored)

```mermaid
stateDiagram-v2
    direction LR
    state check <<choice>>
    [*] --> check
    check --> out_of_stock : quantity ≤ 0
    check --> not_configured : minimum_stock is null
    check --> low_stock : quantity < minimum_stock
    check --> normal : quantity ≥ minimum_stock
```

## Product / variant soft delete (V2-06)

```mermaid
stateDiagram-v2
    [*] --> alive : sync / products/create
    alive --> deleted : products/delete, reconciliation<br/>(after a complete listing),<br/>variant no longer listed
    deleted --> alive : products/create or update<br/>for the same Shopify ID (restored)
```

## Reconciliation run (`ReconciliationRun.status`, V2-23)

```mermaid
stateDiagram-v2
    [*] --> running : Beat 02:30 UTC (scheduled)<br/>or manage.py reconcile_inventory (manual, audited)
    running --> succeeded : all pages read<br/>fixes applied, missing rows soft-deleted
    running --> failed : Shopify / unexpected error<br/>fixes kept, nothing deleted
    succeeded --> [*]
    failed --> [*]
    note right of succeeded
        attention_reason is set when
        variants_fixed ≥ RECONCILIATION_ALERT_FIX_THRESHOLD (25)
        or the 3rd failure in a row.
        V2-18 notifies and sets notified_at.
    end note
```

## Webhook subscription (`WebhookSubscription.status`, V2-16)

```mermaid
stateDiagram-v2
    [*] --> missing : required topic not yet in Shopify
    missing --> active : sync_subscriptions created it
    active --> active : wrong callback URL fixed in place
    missing --> error : create failed (last_error)
    error --> active : next sync succeeded
    active --> missing : app/uninstalled
```

## Privacy request (`ShopifyPrivacyRequest`, V2-29)

```mermaid
stateDiagram-v2
    [*] --> completed : customers/data_request (export stored)<br/>customers/redact (orders anonymised)<br/>shop/redact on an inactive shop (data deleted)
    [*] --> refused : shop/redact while the shop is active
    completed --> completed : export cleared after<br/>PRIVACY_EXPORT_RETENTION_DAYS (30)
```

## Notification (`Notification.status`, V2-18)

```mermaid
stateDiagram-v2
    [*] --> pending : notify() in the caller's transaction<br/>(unique channel + dedupe_key)
    pending --> pending : claimed (attempts += 1, lease)<br/>retryable error → next_attempt_at = backoff
    pending --> sent : notifier.send() OK
    pending --> failed : permanent error (Slack 4xx, bad token)<br/>or attempts = NOTIFICATION_MAX_ATTEMPTS
    pending --> skipped : no e-mail recipients
    failed --> pending : resend (admin action / API), audited
    skipped --> pending : resend
    sent --> [*]
```
