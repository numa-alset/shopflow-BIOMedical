# Customer data and privacy (GDPR)

ShopFlow is an internal ERP for stores in our own Shopify organization (ADR 0001). It
still processes personal data of the stores' customers, so GDPR applies.

## What we store, and why (data minimisation)

| Data | Where | Why | Removed by |
| --- | --- | --- | --- |
| Customer email | `Order.customer_email` | identify who an order belongs to, answer support questions | `customers/redact`, retention, `shop/redact` |
| Full Shopify order JSON (name, address, phone, email) | `ShopifyWebhookEvent.payload` for `orders/*` topics | processing and replaying the webhook | `customers/redact`, retention, `shop/redact` |
| Order lines (SKU, title, quantity, price) | `OrderItem` | business and accounting record | kept, contains no personal data |
| Customer name, address, phone | not stored on orders | not needed by any feature | — |

New features must not store more customer data without updating this table.

Logs, Sentry and error text never contain customer emails or tokens: `apps.common.redaction`
removes them (V2-17, V2-28).

## Retention

`shopify.apply_customer_data_retention`, daily from Celery Beat at 04:00 UTC (by hand:
`python manage.py apply_customer_data_retention [--dry-run]`):

- Orders placed more than `CUSTOMER_DATA_RETENTION_DAYS` ago (default 365, Shopify's order
  date): `customer_email` is cleared and `customer_anonymized_at` is set. Totals and order
  lines stay. The order sync never writes an e-mail back to an anonymised order.
- Stored `orders/*` webhook payloads older than that become `{"id": <order id>, "redacted": true}`.
- Data-request exports older than `PRIVACY_EXPORT_RETENTION_DAYS` (default 30) are cleared.
- `--dry-run` only counts. Running it again changes nothing.

## Shopify compliance webhooks

Handled in `apps/shopify/services/privacy.py`. Each one creates a `ShopifyPrivacyRequest`
record (admin, read-only) that holds no personal data, except a data request's export.

| Topic | What happens |
| --- | --- |
| `customers/data_request` | Collects the customer's orders (listed IDs plus matching email, this shop only) into `export`. **The merchant must send it to the customer**, then it is cleared after 30 days. |
| `customers/redact` | Anonymises those orders and scrubs the matching stored order payloads, this shop only. The customer's email and phone are removed from the request event itself. |
| `shop/redact` | Deletes everything for the shop (products, variants, orders, webhook events, stock history, memberships). **Refused while the shop is still active**, so a live shop is never wiped. |

- These topics are accepted even for inactive shops, because `shop/redact` arrives after
  uninstall. Every other topic still needs an active shop.
- With our connection model (ADR 0001), Shopify does not require these webhooks. We handle
  them anyway, as good practice, and so the switch to public distribution is cheaper.
- They are not registered through `webhookSubscriptionCreate`. Compliance webhooks are set
  in the app's configuration in the Shopify Partner Dashboard / Dev Dashboard, pointing at
  the same receiver URL.
