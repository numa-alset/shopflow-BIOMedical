# V2 tasks

One page per finished V2 task: why it was needed, what changed, design decisions, files,
configuration, how to verify it, tests and follow-ups. Source of truth for status and
acceptance criteria is the ClickUp list **ShopFlow BIOMedical V2 – Kanban**; the delivery log is
[`../V2_ROADMAP.md`](../V2_ROADMAP.md).

## Done (merged into `staging`)

Ordered by batch, in the order they were built.

| Task | Title | Batch | PR |
| --- | --- | --- | --- |
| [V2-01](V2-01.md) | Refactor Django project structure and settings | foundation | — |
| [V2-02](V2-02.md) | Harden API security and production configuration | foundation | — |
| [V2-03](V2-03.md) | Add Shop model and Shopify credential management | foundation | — |
| [V2-04](V2-04.md) | Scope data and uniqueness by shop | foundation | — |
| [V2-25](V2-25.md) | Set up CI pipeline (tests, migrations, lint, security scan) | b1 foundation | #1 |
| [V2-26](V2-26.md) | Fix rate limiting behind a proxy and throttle login | b1 foundation | #2 |
| [V2-34](V2-34.md) | Decide the shop connection model (ADR) | b1 foundation | #3 |
| [V2-11](V2-11.md) | Introduce webhook event state machine | b2 webhooks | #5 |
| [V2-12](V2-12.md) | Make webhook processing idempotent and concurrency-safe | b2 webhooks | #6 |
| [V2-13](V2-13.md) | Add retry policy and dead-letter handling | b2 webhooks | #8 |
| [V2-24](V2-24.md) | Improve Shopify API resilience | b2 webhooks | #9 |
| [V2-17](V2-17.md) | Add structured application logging | b3 deploy | #14 |
| [V2-28](V2-28.md) | Add error tracking with Sentry | b3 deploy | #15 |
| [V2-27](V2-27.md) | Containerize and deploy (Docker, gunicorn, health checks) | b3 deploy | #17 |
| [V2-05](V2-05.md) | Separate Shopify product create and update handlers | b4 domain | #10 |
| [V2-06](V2-06.md) | Implement product deletion and recovery | b4 domain | #11 |
| [V2-10](V2-10.md) | Record inventory movement history | b4 domain | #12 |
| [V2-07](V2-07.md) | Implement targeted inventory-level synchronization | b4 domain | #13 |
| [V2-29](V2-29.md) | Customer data privacy (GDPR) and Shopify compliance webhooks | b4 domain | #16 |
| [V2-14](V2-14.md) | Set up Celery workers and Redis | b5 async | #23 |
| [V2-15](V2-15.md) | Dispatch webhook processing asynchronously | b5 async | #24 |
| [V2-16](V2-16.md) | Manage Shopify webhook subscriptions | b5 async | #22 |
| [V2-23](V2-23.md) | Build inventory reconciliation jobs | b5 async | #22 |
| [V2-20](V2-20.md) | Add audit trail for sensitive operations | b6 security | #18 |
| [V2-09](V2-09.md) | Build low-stock alert lifecycle | b7 ops | #21 |

25 tasks. Test suite: 71 tests at the start of V2 → **417** now.

## Not done

| Task | Title | Status | Notes |
| --- | --- | --- | --- |
| V2-18 | Notification adapters (Slack + admin e-mail) | to do | outbox ready: `InventoryAlert`, `ReconciliationRun.attention_reason`, dead events |
| V2-19 | Management APIs (events, notifications, subscriptions, alerts) | to do | audit actions and selectors are ready to expose |
| V2-21 | Monitoring, metrics and tracing | to do | `SENTRY_TRACES_SAMPLE_RATE`, request/correlation IDs in place |
| V2-08 | Minimum-stock metafield in Shopify | archived / V3 | `ProductVariant.minimum_stock` stays local |
| V2-22 | Order lifecycle sync (updated, cancelled, fulfilled) | archived / V3 | only `orders/create` today |
| V2-30 | Database backups and tested restore | archived / V3 | interim `pg_dump` cron in the deployment guide |
| V2-31 | Data retention and cleanup jobs | archived / V3 | GDPR retention already runs daily from Beat; purging old webhook events / logs is left |
| V2-32 | Encryption key rotation for Shopify tokens | archived / V3 | losing/changing the key forces reconnects |
| V2-33 | JWT rotation, blacklist, logout | archived / V3 | refresh tokens can't be revoked yet |
| V2-35 | Developer docs and runbooks | this documentation set | |
| V2-36 | Frontend management dashboard | archived / V3 | after backend V2 |

## Timeline

```mermaid
flowchart LR
    f["Foundation<br/>V2-01 · 02 · 03 · 04"] --> b1["b1<br/>V2-25 CI · 26 throttling · 34 ADR"]
    b1 --> b2["b2 webhooks<br/>V2-11 · 12 · 13 · 24"]
    b2 --> b4["b4 domain<br/>V2-05 · 06 · 10 · 07 · 29"]
    b2 --> b3["b3 deploy<br/>V2-17 · 28 · 27"]
    b4 --> b6["b6<br/>V2-20 audit"]
    b3 --> b6
    b6 --> b5["b5 async<br/>V2-16 · 23 · 09 · 14 · 15"]
    b5 --> next["next<br/>V2-18 · 19 · 21"]
```
