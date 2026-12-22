# Data model

Every domain table belongs to a `Shop` (multi-tenant since V2-03/V2-04). Unique constraints
are scoped by shop, so two shops can hold the same Shopify IDs, SKUs or webhook IDs.

- [ER diagram](#er-diagram) – tables, keys, relationships
- [UML class diagram](#uml-class-diagram) – models with their main behaviour and the services that own them
- [Constraints and indexes](#constraints-and-indexes)
- [Deletion behaviour](#deletion-behaviour)

## ER diagram

```mermaid
erDiagram
    USER ||--o{ SHOP_MEMBERSHIP : "has"
    SHOP ||--o{ SHOP_MEMBERSHIP : "has"
    SHOP ||--o{ PRODUCT : "owns"
    SHOP ||--o{ PRODUCT_VARIANT : "owns"
    PRODUCT ||--o{ PRODUCT_VARIANT : "has"
    SHOP ||--o{ ORDER : "owns"
    ORDER ||--|{ ORDER_ITEM : "contains"
    PRODUCT_VARIANT |o--o{ ORDER_ITEM : "snapshot of (SET_NULL)"
    SHOP ||--o{ SHOPIFY_WEBHOOK_EVENT : "receives"
    SHOP ||--o{ WEBHOOK_SUBSCRIPTION : "subscribes"
    SHOP |o--o{ SHOPIFY_PRIVACY_REQUEST : "SET_NULL"
    SHOPIFY_WEBHOOK_EVENT |o--o{ SHOPIFY_PRIVACY_REQUEST : "SET_NULL"
    SHOP ||--o{ INVENTORY_MOVEMENT : "owns"
    PRODUCT_VARIANT ||--o{ INVENTORY_MOVEMENT : "history"
    SHOPIFY_WEBHOOK_EVENT |o--o{ INVENTORY_MOVEMENT : "caused (SET_NULL)"
    SHOP ||--o{ INVENTORY_ALERT : "owns"
    PRODUCT_VARIANT ||--o{ INVENTORY_ALERT : "alerts"
    SHOP ||--o{ RECONCILIATION_RUN : "owns"
    USER |o--o{ RECONCILIATION_RUN : "triggered_by (SET_NULL)"
    SHOP ||--o{ NOTIFICATION : "outbox"
    SHOP ||--o{ NOTIFICATION_ROUTE : "routing overrides"
    USER |o--o{ AUDIT_LOG : "actor (SET_NULL)"
    SHOP |o--o{ AUDIT_LOG : "SET_NULL"

    USER {
        int id PK
        string username
        bool is_staff
    }
    SHOP {
        int id PK
        string name
        string domain UK "normalized: store.myshopify.com"
        bool is_active
        text shopify_access_token "Fernet-encrypted"
        datetime shopify_token_expires_at
        string shopify_connection_status "disconnected|connected|error"
        datetime shopify_last_checked_at
        text shopify_last_error
    }
    SHOP_MEMBERSHIP {
        int id PK
        int user_id FK
        int shop_id FK
        string role "owner|admin|staff"
    }
    PRODUCT {
        int id PK
        int shop_id FK
        string shopify_product_id "GID"
        string name
        string slug
        string status
        datetime shopify_updated_at "out-of-order guard"
        bool is_deleted
        datetime deleted_at
    }
    PRODUCT_VARIANT {
        int id PK
        int shop_id FK
        int product_id FK
        string shopify_variant_id "GID"
        string shopify_inventory_item_id
        string sku
        decimal price
        int inventory_quantity "written only by record_stock_change"
        datetime shopify_inventory_updated_at
        int minimum_stock "ERP-owned, nullable"
        bool is_deleted
        datetime deleted_at
    }
    ORDER {
        int id PK
        int shop_id FK
        string shopify_order_id
        string name "e.g. #1001"
        string customer_email "PII, redactable"
        datetime customer_anonymized_at
        string currency
        string status "derived from Shopify's states"
        string financial_status
        string fulfillment_status
        datetime cancelled_at
        decimal total
        datetime shopify_created_at "order date"
        datetime shopify_updated_at "older data is never applied"
        bool is_deleted
        datetime deleted_at
    }
    ORDER_ITEM {
        int id PK
        int order_id FK
        int variant_id FK "nullable"
        string shopify_line_item_id
        string shopify_variant_id
        string sku_snapshot
        string product_title_snapshot
        int quantity
        decimal unit_price
    }
    SHOPIFY_WEBHOOK_EVENT {
        int id PK
        int shop_id FK
        string webhook_id "X-Shopify-Webhook-Id"
        string topic
        string shop_domain
        json payload
        string status "pending|processing|retry|succeeded|dead"
        int attempts
        datetime next_attempt_at
        text last_error "redacted"
        uuid correlation_id
        datetime triggered_at
        datetime received_at
        datetime started_at
        datetime processed_at
    }
    WEBHOOK_SUBSCRIPTION {
        int id PK
        int shop_id FK
        string topic
        string callback_url
        string shopify_subscription_id
        string status "active|missing|error"
        datetime last_synced_at
        text last_error
    }
    SHOPIFY_PRIVACY_REQUEST {
        int id PK
        string kind "data_request|customers_redact|shop_redact"
        string status "completed|refused"
        int shop_id FK
        string shop_domain
        string shopify_customer_id
        int orders_affected
        json export "cleared after 30 days"
        int webhook_event_id FK
    }
    INVENTORY_MOVEMENT {
        int id PK
        int shop_id FK
        int variant_id FK
        int previous_quantity
        int new_quantity
        int delta
        string source "webhook|sync|reconciliation|manual"
        int webhook_event_id FK
        datetime created_at
    }
    INVENTORY_ALERT {
        int id PK
        int shop_id FK
        int variant_id FK
        string kind "low_stock|out_of_stock"
        string status "active|resolved"
        int threshold
        int quantity_at_trigger
        datetime triggered_at
        int quantity_at_resolution
        datetime resolved_at
        datetime notified_at "V2-18 outbox"
        datetime resolution_notified_at
    }
    RECONCILIATION_RUN {
        int id PK
        int shop_id FK
        string trigger "scheduled|manual"
        int triggered_by_id FK
        string status "running|succeeded|failed"
        datetime started_at
        datetime finished_at
        int variants_checked
        int variants_fixed
        int variants_failed
        int products_soft_deleted
        int variants_soft_deleted
        string attention_reason
        datetime notified_at
    }
    NOTIFICATION {
        int id PK
        int shop_id FK
        string event_type
        string severity "info|warning|critical"
        string channel "slack|email"
        string title
        text body
        string status "pending|sent|failed|skipped"
        int attempts
        datetime next_attempt_at
        datetime sent_at
        text last_error "redacted"
        string dedupe_key "unique per channel"
        json recipients
        json context
    }
    NOTIFICATION_ROUTE {
        int id PK
        int shop_id FK
        string event_type UK "with shop"
        bool slack_enabled
        bool email_enabled
        string email_min_severity
    }
    AUDIT_LOG {
        int id PK
        int actor_id FK
        string actor_label "username or system"
        int shop_id FK
        string action
        string entity_type
        string entity_id
        json before
        json after
        ip ip
        string request_id
        datetime created_at
    }
```

## UML class diagram

Models (with their key behaviour) and the services that are allowed to change them.

```mermaid
classDiagram
    direction LR

    class Shop {
        +name: str
        +domain: str
        +is_active: bool
        -shopify_access_token: EncryptedTextField
        +shopify_connection_status: ConnectionStatus
        +save() normalizes domain
    }
    class ShopMembership {
        +role: Role
    }
    class Role {
        <<enumeration>>
        owner
        admin
        staff
    }
    class Product {
        +shopify_product_id: str
        +name: str
        +slug: str
        +shopify_updated_at: datetime
        +is_deleted: bool
        +objects: SoftDeleteQuerySet
    }
    class SoftDeleteQuerySet {
        +alive() QuerySet
        +deleted() QuerySet
    }
    class ProductVariant {
        +sku: str
        +inventory_quantity: int
        +minimum_stock: int?
        +is_deleted: bool
        +stock_status() str
    }
    class Order {
        +shopify_order_id: str
        +customer_email: str
        +total: Decimal
        +status: Status
    }
    class OrderItem {
        +sku_snapshot: str
        +product_title_snapshot: str
        +quantity: int
        +unit_price: Decimal
    }
    class ShopifyWebhookEvent {
        +webhook_id: str
        +topic: str
        +payload: JSON
        +status: WebhookEventStatus
        +attempts: int
        +next_attempt_at: datetime
        +correlation_id: UUID
    }
    class WebhookEventStatus {
        <<enumeration>>
        pending
        processing
        retry
        succeeded
        dead
    }
    class WebhookSubscription {
        +topic: str
        +callback_url: str
        +status: active|missing|error
    }
    class ShopifyPrivacyRequest {
        +kind: str
        +status: completed|refused
        +export: JSON
    }
    class InventoryMovement {
        <<append-only>>
        +previous_quantity: int
        +new_quantity: int
        +delta: int
        +source: Source
        +save() refuses updates
        +delete() refuses
    }
    class InventoryAlert {
        +kind: low_stock|out_of_stock
        +status: active|resolved
        +threshold: int
    }
    class ReconciliationRun {
        +trigger: scheduled|manual
        +status: running|succeeded|failed
        +variants_fixed: int
        +attention_reason: str
    }
    class AuditLog {
        <<append-only>>
        +actor_label: str
        +action: str
        +before: JSON
        +after: JSON
    }

    Shop "1" -- "*" ShopMembership
    ShopMembership --> Role
    Shop "1" -- "*" Product
    Product "1" -- "*" ProductVariant
    Product ..> SoftDeleteQuerySet : manager
    Shop "1" -- "*" Order
    Order "1" *-- "1..*" OrderItem
    OrderItem "*" --> "0..1" ProductVariant : SET_NULL
    Shop "1" -- "*" ShopifyWebhookEvent
    ShopifyWebhookEvent --> WebhookEventStatus
    Shop "1" -- "*" WebhookSubscription
    ProductVariant "1" -- "*" InventoryMovement
    InventoryMovement "*" --> "0..1" ShopifyWebhookEvent : SET_NULL
    ProductVariant "1" -- "*" InventoryAlert
    Shop "1" -- "*" ReconciliationRun
    Shop "0..1" -- "*" AuditLog
    Shop "0..1" -- "*" ShopifyPrivacyRequest

    class record_stock_change {
        <<service>>
        inventory.services
    }
    class webhook_events {
        <<service>>
        mark_processing() mark_succeeded()
        mark_retry() mark_dead() requeue()
        claim_event() claim_due_events()
    }
    class alerts {
        <<service>>
        evaluate_stock_alerts()
        mark_alert_notified()
    }
    class audit_record {
        <<service>>
        audit.services.record()
    }
    record_stock_change ..> ProductVariant : only writer of inventory_quantity
    record_stock_change ..> InventoryMovement : creates
    record_stock_change ..> alerts : calls
    alerts ..> InventoryAlert : opens / resolves
    webhook_events ..> ShopifyWebhookEvent : only writer of status
    audit_record ..> AuditLog : creates
```

## Constraints and indexes

| Table | Constraint / index | Why |
| --- | --- | --- |
| `Shop` | `domain` unique, normalized to `<store>.myshopify.com` on save | webhook lookup by `X-Shopify-Shop-Domain` must match |
| `ShopMembership` | unique `(user, shop)` | one role per user per shop |
| `Product` | unique `(shop, shopify_product_id)`, unique `(shop, slug)` | idempotent `update_or_create`; deleted products get `<slug>-deleted-<pk>` |
| `ProductVariant` | unique `(shop, shopify_variant_id)`, unique `(shop, shopify_inventory_item_id)` (when set) | idempotent sync; inventory webhooks look variants up by inventory item |
| `Order` | unique `(shop, shopify_order_id)` | replayed `orders/create` never duplicates |
| `OrderItem` | unique `(order, shopify_line_item_id)` (when set) | updates change items in place |
| `ShopifyWebhookEvent` | unique `(shop, webhook_id)`; index `(status, next_attempt_at)` | dedupe Shopify retries; fast "what is due?" query |
| `WebhookSubscription` | unique `(shop, topic)` | one row per required topic |
| `InventoryMovement` | index `(shop, variant, created_at)` | history per variant |
| `InventoryAlert` | partial unique `(variant, kind) WHERE status='active'`; index `(shop, status, triggered_at)` | at most one open alert per kind |
| `ReconciliationRun` | index `(shop, started_at)` | latest runs, failure streak |
| `Notification` | unique `(channel, dedupe_key)`; index `(status, next_attempt_at)`, `(shop, created_at)` | each fact once per channel; fast sweeper query |
| `NotificationRoute` | unique `(shop, event_type)` | one override per event type |
| `AuditLog` | index `(shop, created_at)`, `(entity_type, entity_id)` | "what happened in this shop / to this entity" |

Several unique constraints have a twin for `shop IS NULL` rows; those exist only because
`shop` was added as a nullable FK in V2-04 on an empty database.

## Deletion behaviour

| When this is deleted… | …this happens | Why |
| --- | --- | --- |
| `Shop` (only via `shop/redact`, inactive shops) | cascades to products, variants, orders, events, history, memberships, subscriptions | GDPR: delete everything for an uninstalled shop |
| Product in Shopify | **soft delete** (`is_deleted`, `deleted_at`), alerts resolved | order lines keep their link; a later create/update restores it |
| `ProductVariant` row | `OrderItem.variant` → `NULL`, snapshot fields keep the history | orders stay readable |
| `ShopifyWebhookEvent` | `InventoryMovement.webhook_event` → `NULL` | purging old events keeps stock history |
| `User` | `AuditLog.actor` → `NULL`, `actor_label` keeps the name | audit survives user removal |
