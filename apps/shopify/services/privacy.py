"""Customer data privacy (GDPR) and Shopify compliance webhooks (V2-29).

What we store about customers (data minimisation, see docs/PRIVACY.md):

- ``Order.customer_email``: the only customer field on orders.
- Stored webhook payloads of ``orders/*`` topics (``ShopifyWebhookEvent.payload``)
  contain Shopify's full order JSON, including name, address and phone.

Both are covered by redaction (``customers/redact``), shop deletion
(``shop/redact``) and retention (``apply_customer_data_retention``).
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.orders.models import Order
from apps.shopify.models import ShopifyPrivacyRequest, ShopifyWebhookEvent

logger = logging.getLogger(__name__)

ORDER_GID_PREFIX = "gid://shopify/Order/"
Kind = ShopifyPrivacyRequest.Kind
Status = ShopifyPrivacyRequest.Status


class InvalidPrivacyPayload(ValidationError):
    """A compliance webhook payload we cannot act on. Not retried (goes to dead)."""


# --------------------------------------------------
# Building blocks
# --------------------------------------------------

def anonymize_orders(orders):
    """Remove customer data from orders; business data (totals, items) stays."""
    return orders.filter(customer_anonymized_at__isnull=True).update(
        customer_email="", customer_anonymized_at=timezone.now()
    )


def _redacted_payload(payload):
    keep_id = payload.get("id") if isinstance(payload, dict) else None
    return {"id": keep_id, "redacted": True}


def scrub_order_payloads(events):
    """Replace stored order webhook payloads with ``{"id": ..., "redacted": true}``."""
    scrubbed = 0
    for event in events.exclude(payload__has_key="redacted").only("pk", "payload"):
        ShopifyWebhookEvent.objects.filter(pk=event.pk).update(
            payload=_redacted_payload(event.payload)
        )
        scrubbed += 1
    return scrubbed


def _customer(payload):
    if not isinstance(payload, dict) or not isinstance(payload.get("customer"), dict):
        raise InvalidPrivacyPayload("Compliance payload has no customer.")
    customer = payload["customer"]
    if not customer.get("id") and not customer.get("email"):
        raise InvalidPrivacyPayload("Compliance payload customer has no id or email.")
    return customer


def _order_ids(payload, key):
    ids = payload.get(key) or []
    if not isinstance(ids, list):
        raise InvalidPrivacyPayload(f"{key} must be a list.")
    return [f"{ORDER_GID_PREFIX}{order_id}" for order_id in ids if str(order_id).isdecimal()]


def _customer_orders(shop, customer, order_gids):
    match = Q(shopify_order_id__in=order_gids)
    if customer.get("email"):
        match |= Q(customer_email__iexact=customer["email"])
    return Order.objects.filter(shop=shop).filter(match)


def _customer_order_events(shop, customer, order_gids):
    numeric_ids = [int(gid.rsplit("/", 1)[1]) for gid in order_gids]
    match = Q(payload__id__in=numeric_ids)
    if customer.get("email"):
        match |= Q(payload__email=customer["email"]) | Q(
            payload__customer__email=customer["email"]
        )
    if customer.get("id"):
        match |= Q(payload__customer__id=customer["id"])
    return ShopifyWebhookEvent.objects.filter(shop=shop, topic__startswith="orders/").filter(match)


def _strip_customer_from_event(event):
    """Remove the customer's email/phone from the compliance event itself."""
    payload = dict(event.payload)
    customer = payload.get("customer") or {}
    payload["customer"] = {"id": customer.get("id"), "redacted": True}
    ShopifyWebhookEvent.objects.filter(pk=event.pk).update(payload=payload)
    event.payload = payload


def _record(event, kind, **fields):
    return ShopifyPrivacyRequest.objects.create(
        kind=kind,
        shop=event.shop,
        shop_domain=event.shop_domain,
        webhook_event=event,
        **fields,
    )


# --------------------------------------------------
# Compliance webhook handlers
# --------------------------------------------------

@transaction.atomic
def handle_customers_data_request(event):
    """Collect what we store about one customer, for the merchant to send on."""
    customer = _customer(event.payload)
    order_gids = _order_ids(event.payload, "orders_requested")
    orders = list(
        _customer_orders(event.shop, customer, order_gids)
        .prefetch_related("items")
        .order_by("shopify_created_at", "pk")
    )
    export = {
        "orders": [
            {
                "shopify_order_id": order.shopify_order_id,
                "created_at": order.shopify_created_at.isoformat(),
                "customer_email": order.customer_email,
                "status": order.status,
                "currency": order.currency,
                "total": str(order.total),
                "items": [
                    {
                        "sku": item.sku_snapshot,
                        "title": item.product_title_snapshot,
                        "quantity": item.quantity,
                        "unit_price": str(item.unit_price),
                    }
                    for item in order.items.all()
                ],
            }
            for order in orders
        ]
    }
    request = _record(
        event,
        Kind.DATA_REQUEST,
        shopify_customer_id=str(customer.get("id") or ""),
        shopify_request_id=str((event.payload.get("data_request") or {}).get("id") or ""),
        orders_affected=len(orders),
        export=export,
        note="Send the export to the merchant; it is cleared automatically later.",
    )
    _strip_customer_from_event(event)
    logger.warning(
        "Customer data request received; export ready in privacy request %s", request.pk
    )
    return {"action": "collected", "privacy_request": request.pk, "orders": len(orders)}


@transaction.atomic
def handle_customers_redact(event):
    """Erase one customer's personal data in this shop. Orders stay, anonymised."""
    customer = _customer(event.payload)
    order_gids = _order_ids(event.payload, "orders_to_redact")

    orders_anonymized = anonymize_orders(_customer_orders(event.shop, customer, order_gids))
    payloads_scrubbed = scrub_order_payloads(
        _customer_order_events(event.shop, customer, order_gids)
    )
    _strip_customer_from_event(event)
    request = _record(
        event,
        Kind.CUSTOMERS_REDACT,
        shopify_customer_id=str(customer.get("id") or ""),
        orders_affected=orders_anonymized,
        note=f"{payloads_scrubbed} stored webhook payload(s) scrubbed.",
    )
    logger.info(
        "Customer redacted: %s order(s) anonymised, %s payload(s) scrubbed",
        orders_anonymized,
        payloads_scrubbed,
    )
    return {
        "action": "redacted",
        "privacy_request": request.pk,
        "orders_anonymized": orders_anonymized,
        "payloads_scrubbed": payloads_scrubbed,
    }


@transaction.atomic
def handle_shop_redact(event):
    """Delete everything we store for a shop that has uninstalled the app.

    Refused (recorded, nothing deleted) while the shop is still active: a
    redact request must never wipe a live shop. Only an inactive shop (set by
    app/uninstalled, V2-16, or by an admin) is deleted. The connection status
    is not used: new shops start "disconnected" before their first test.
    """
    shop = event.shop
    domain = event.shop_domain

    if shop.is_active:
        request = _record(
            event,
            Kind.SHOP_REDACT,
            status=Status.REFUSED,
            note="Shop is still active; nothing was deleted. Deactivate it first if intended.",
        )
        logger.warning("Refused shop/redact for active shop %s", domain)
        return {"action": "refused_shop_active", "privacy_request": request.pk}

    # This event belongs to the shop and would be deleted with it (CASCADE).
    # Detach it so the worker can still mark it succeeded, and keep no data on it.
    ShopifyWebhookEvent.objects.filter(pk=event.pk).update(
        shop=None, payload={"shop_domain": domain, "redacted": True}
    )
    event.shop_id = None
    orders = Order.objects.filter(shop=shop).count()
    request = ShopifyPrivacyRequest.objects.create(
        kind=Kind.SHOP_REDACT,
        shop=None,
        shop_domain=domain,
        webhook_event=event,
        orders_affected=orders,
        note="All shop data deleted.",
    )
    # Cascades to products, variants, orders, webhook events, stock history, memberships.
    shop.delete()
    logger.warning("Shop %s redacted: all data deleted", domain)
    return {"action": "shop_deleted", "privacy_request": request.pk, "orders_deleted": orders}


# --------------------------------------------------
# Retention
# --------------------------------------------------

def apply_retention(*, days=None, export_days=None, dry_run=False, now=None):
    """Anonymise customer data older than the retention period. Safe to run repeatedly."""
    now = now or timezone.now()
    days = settings.CUSTOMER_DATA_RETENTION_DAYS if days is None else days
    export_days = settings.PRIVACY_EXPORT_RETENTION_DAYS if export_days is None else export_days
    cutoff = now - timedelta(days=days)

    orders = Order.objects.filter(
        shopify_created_at__lt=cutoff, customer_anonymized_at__isnull=True
    ).exclude(customer_email="")
    events = ShopifyWebhookEvent.objects.filter(
        topic__startswith="orders/", received_at__lt=cutoff
    ).exclude(payload__has_key="redacted")
    exports = ShopifyPrivacyRequest.objects.filter(
        kind=Kind.DATA_REQUEST, created_at__lt=now - timedelta(days=export_days)
    ).exclude(export={})

    if dry_run:
        return {"orders": orders.count(), "payloads": events.count(), "exports": exports.count()}

    with transaction.atomic():
        result = {
            "orders": anonymize_orders(orders),
            "payloads": scrub_order_payloads(events),
            "exports": exports.update(export={}),
        }
    logger.info("Customer data retention applied: %s", result)
    return result
