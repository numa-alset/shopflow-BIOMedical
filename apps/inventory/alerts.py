"""Low-stock alert lifecycle (V2-09).

The threshold is the local ``ProductVariant.minimum_stock`` (the Shopify
metafield of V2-08 is archived). Low/out-of-stock alerts are opt-in: a variant
without a minimum gets none, and removing the minimum resolves any open one.

Oversold is the exception: stock below 0 means orders were taken that can't be
fulfilled from stock, so it alerts for every tracked variant, minimum or not.
Untracked variants (Shopify doesn't count their stock) never alert.

    untracked                       → none
    stock < 0                       → oversold (always)
    no minimum                      → none
    stock == 0                      → out_of_stock
    0 < stock < minimum_stock       → low_stock
    stock >= minimum_stock          → none

At most one alert is active per variant: going from low to out of stock
resolves the low-stock alert and opens an out-of-stock one, and back.

Call ``evaluate_stock_alerts`` with the variant row locked, inside the
transaction that changed its stock or minimum. ``record_stock_change`` and
``update_variant_minimum_stock`` already do.
"""

import logging

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.inventory.models import InventoryAlert
from apps.products.models import ProductVariant

logger = logging.getLogger(__name__)

Kind = InventoryAlert.Kind
Status = InventoryAlert.Status


def alert_kind(quantity, minimum_stock, tracked=True):
    """The alert a variant should have now, or None."""
    if not tracked:
        return None
    if quantity < 0:
        return Kind.OVERSOLD
    if minimum_stock is None:
        return None
    if quantity <= 0:
        return Kind.OUT_OF_STOCK
    if quantity < minimum_stock:
        return Kind.LOW_STOCK
    return None


def _resolve(alert, quantity, now):
    alert.status = Status.RESOLVED
    alert.quantity_at_resolution = quantity
    alert.resolved_at = now
    alert.save(update_fields=["status", "quantity_at_resolution", "resolved_at"])
    logger.info("Stock alert resolved: %s variant=%s", alert.kind, alert.variant_id)


def evaluate_stock_alerts(variant, *, now=None):
    """Open or resolve alerts so they match the variant's current stock.

    Returns ``{"opened": [alerts], "resolved": [alerts]}``. Running it again
    without a change opens and resolves nothing.
    """
    now = now or timezone.now()
    quantity = variant.inventory_quantity
    wanted = (
        None
        if variant.is_deleted
        else alert_kind(quantity, variant.minimum_stock, variant.inventory_tracked)
    )
    active = list(
        InventoryAlert.objects.select_for_update().filter(variant=variant, status=Status.ACTIVE)
    )

    resolved = []
    for alert in active:
        if alert.kind != wanted:
            _resolve(alert, quantity, now)
            resolved.append(alert)

    opened = []
    if wanted and not any(alert.kind == wanted for alert in active):
        alert = InventoryAlert.objects.create(
            shop_id=variant.shop_id,
            variant=variant,
            kind=wanted,
            # Oversold alerts can open without a minimum; 0 is the line they crossed.
            threshold=variant.minimum_stock or 0,
            quantity_at_trigger=quantity,
            triggered_at=now,
        )
        opened.append(alert)
        logger.info(
            "Stock alert opened: %s variant=%s quantity=%s minimum=%s",
            wanted,
            variant.pk,
            quantity,
            variant.minimum_stock,
        )

    return {"opened": opened, "resolved": resolved}


def resolve_alerts_for_deleted_variants(variant_ids, *, now=None):
    """Soft-deleted variants are out of the catalog: close their alerts.

    For the bulk soft-delete paths, which update rows without loading them.
    """
    now = now or timezone.now()
    return InventoryAlert.objects.filter(
        variant_id__in=list(variant_ids), status=Status.ACTIVE
    ).update(status=Status.RESOLVED, resolved_at=now)


def refresh_shop_alerts(shop):
    """Evaluate every variant of ``shop`` that has a minimum, negative stock or an open alert.

    For alerts that should exist but don't yet: variants that were already low
    when alerts were introduced, or after a bulk change that skipped the check.
    """
    counts = {"opened": 0, "resolved": 0}
    variant_ids = (
        ProductVariant.objects.filter(shop=shop)
        .filter(
            Q(minimum_stock__isnull=False)
            | Q(inventory_quantity__lt=0)
            | Q(inventory_alerts__status=Status.ACTIVE)
        )
        .values_list("pk", flat=True)
        .distinct()
    )
    for variant_id in list(variant_ids):
        with transaction.atomic():
            variant = ProductVariant.objects.select_for_update().get(pk=variant_id)
            result = evaluate_stock_alerts(variant)
        counts["opened"] += len(result["opened"])
        counts["resolved"] += len(result["resolved"])
    return counts


# --------------------------------------------------
# Notification outbox (sending is V2-18)
# --------------------------------------------------


def pending_open_notifications(shop=None):
    """Alerts whose "opened" message has not been sent yet."""
    alerts = InventoryAlert.objects.filter(notified_at__isnull=True)
    if shop is not None:
        alerts = alerts.filter(shop=shop)
    return alerts.select_related("variant", "variant__product", "shop").order_by("triggered_at")


def pending_resolution_notifications(shop=None):
    """Resolved alerts whose "resolved" message has not been sent yet."""
    alerts = InventoryAlert.objects.filter(
        status=Status.RESOLVED, resolution_notified_at__isnull=True
    )
    if shop is not None:
        alerts = alerts.filter(shop=shop)
    return alerts.select_related("variant", "variant__product", "shop").order_by("resolved_at")


def mark_alert_notified(alert, *, resolution=False, now=None):
    """Record that a message was sent. Returns False if it already was.

    A guarded ``UPDATE ... WHERE <field> IS NULL``, so two workers can never
    both record the same message.
    """
    field = "resolution_notified_at" if resolution else "notified_at"
    now = now or timezone.now()
    updated = InventoryAlert.objects.filter(pk=alert.pk, **{f"{field}__isnull": True}).update(
        **{field: now}
    )
    if updated:
        setattr(alert, field, now)
    return bool(updated)
