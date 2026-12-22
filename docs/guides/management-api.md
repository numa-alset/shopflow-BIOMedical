# Management API

One backend API to inspect and operate ShopFlow (V2-19). The dashboard's Operations pages
(V2-36) are built on it; Swagger UI, curl or any HTTP client work too.

The frontend's types are generated from this API's OpenAPI schema. After changing a
serializer, run `npm run api:update` in `frontend/` and commit `openapi.yaml` and
`src/api/schema.d.ts`; CI fails otherwise.

- **Interactive docs:** `/api/docs/` (Swagger UI). **OpenAPI schema:** `/api/schema/`.
  In production both need a signed-in user.
- **Auth:** `Authorization: Bearer <access token>` from `POST /api/auth/login/`.
- **Shop:** every endpoint works on one shop. Add `?shop_id=<id>` when you belong to more
  than one active shop.
- **Roles:** every member (`owner`, `admin`, `staff`) can read. Actions marked **W** need
  `owner` or `admin`. The audit log is owners/admins only. Outsiders get `403`; another
  shop's objects are `404`.
- **Lists** are paginated: `?page=2&page_size=100` (max 200), `?search=`, `?ordering=`.
- **Audit:** every write action creates an audit entry (V2-20).
- **Dates** in filters: ISO date (`2026-12-10`, whole day) or datetime.

## Endpoints

### Webhook events

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/api/manage/webhook-events/` | filters `status` (comma list), `topic`, `received_after`, `received_before`; search `webhook_id` |
| GET | `/api/manage/webhook-events/{id}/` | detail; `payload` only for owners/admins (customer data) |
| GET | `/api/manage/webhook-events/dead/` | dead-letter view |
| GET | `/api/manage/webhook-events/stats/` | `{total, by_status, failure_rate}`; same filters as the list. `failure_rate = dead / (succeeded + dead)` |
| POST **W** | `/api/manage/webhook-events/{id}/replay/` | dead → pending; `409` if not dead |
| POST **W** | `/api/manage/webhook-events/replay/` | bulk: `{"ids": [1, 2]}` or `{"all_dead": true, "topic": "orders/create"}`; max 500; returns `{replayed, skipped}` |

### Notifications (V2-18)

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/api/manage/notifications/` | filters `status`, `channel`, `event_type`, `severity`, `created_after`, `created_before` |
| GET | `/api/manage/notifications/{id}/` | |
| POST **W** | `/api/manage/notifications/{id}/resend/` | failed/skipped → pending; `409` otherwise |
| GET | `/api/manage/notification-routes/` | effective routing for every event type, `is_default` when no override |
| GET | `/api/manage/notification-routes/{event_type}/` | |
| PUT **W** | `/api/manage/notification-routes/{event_type}/` | `{"slack_enabled": true, "email_enabled": true, "email_min_severity": "warning"}` |

### Webhook subscriptions (V2-16)

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/api/manage/webhook-subscriptions/` | per topic: status, callback URL, last error |
| GET | `/api/manage/webhook-subscriptions/health/` | `{active, missing, error, required, healthy}` |
| POST **W** | `/api/manage/webhook-subscriptions/sync/` | sync now; `503` without `SHOPIFY_WEBHOOK_BASE_URL`, `502` on Shopify errors |

### Alerts and minimum stock (V2-09)

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/api/manage/alerts/` | filters `status` (`active`, `resolved`), `kind` (`low_stock`, `out_of_stock`), `triggered_after`, `triggered_before`; search SKU / product |
| PATCH **W** | `/api/manage/variants/{id}/minimum-stock/` | `{"minimum_stock": 50}` or `null`; opens / resolves alerts. Same as `/api/products/variants/{id}/minimum-stock/` |

### Reconciliation (V2-23)

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/api/manage/reconciliation-runs/` | filters `status`, `started_after`, `started_before` |
| GET | `/api/manage/reconciliation-runs/{id}/` | |
| POST **W** | `/api/manage/reconciliation-runs/run/` | queues a manual run (`202`); `409` if the shop isn't connected or a run started less than `RECONCILIATION_RUN_LOCK_SECONDS` ago is still running |

### Shop connection (V2-03)

| Method | Path | Notes |
| --- | --- | --- |
| GET | `/api/manage/shop/` | connection status, last check, last error, `has_access_token`, subscription health |
| POST **W** | `/api/manage/shop/test-connection/` | same as `/api/shopify/test-connection/` |
| POST **W** | `/api/manage/shop/disconnect/` | same as `/api/shopify/disconnect/` |
| POST **W** | `/api/manage/shop/sync-catalog/` | queue a full catalog sync (202; 409 when not connected) |
| POST **W** | `/api/manage/shop/sync-orders/` | queue a full order sync (202; 409 when not connected) |

### Audit log (V2-20)

| Method | Path | Notes |
| --- | --- | --- |
| GET (owner/admin) | `/api/manage/audit-log/` | filters `action`, `entity_type`, `entity_id`, `created_after`, `created_before` |

## Examples

```bash
ACCESS=$(curl -s -X POST http://127.0.0.1:8000/api/auth/login/ -H 'Content-Type: application/json' \
  -d '{"username":"demo","password":"Demo-pass-123"}' | python -c 'import json,sys;print(json.load(sys.stdin)["access"])')
H="Authorization: Bearer $ACCESS"

curl -s -H "$H" 'http://127.0.0.1:8000/api/manage/webhook-events/stats/?received_after=2026-12-01'
curl -s -H "$H" 'http://127.0.0.1:8000/api/manage/webhook-events/?status=dead,retry&topic=products/update'
curl -s -X POST -H "$H" -H 'Content-Type: application/json' \
  -d '{"all_dead": true, "topic": "products/update"}' http://127.0.0.1:8000/api/manage/webhook-events/replay/
curl -s -X PUT -H "$H" -H 'Content-Type: application/json' \
  -d '{"slack_enabled": true, "email_enabled": false, "email_min_severity": "critical"}' \
  http://127.0.0.1:8000/api/manage/notification-routes/stock_alert.resolved/
curl -s -X POST -H "$H" http://127.0.0.1:8000/api/manage/reconciliation-runs/run/
```
