"""The single way to change stock (V2-10)."""

import logging

from django.db import transaction

from apps.inventory.alerts import evaluate_stock_alerts
from apps.inventory.models import InventoryMovement
from apps.products.models import ProductVariant

logger = logging.getLogger(__name__)


@transaction.atomic
def record_stock_change(variant, new_quantity, *, source, webhook_event=None):
    """Set a variant's stock and record the change, in one transaction.

    Returns the new ``InventoryMovement``, or ``None`` when the quantity is
    already ``new_quantity`` (nothing is written). The variant row is locked,
    so concurrent changes are recorded one after the other with correct
    previous quantities. ``variant`` (the caller's instance) is updated too.
    """
    if source not in InventoryMovement.Source.values:
        raise ValueError(f"Unknown stock change source: {source!r}")
    if isinstance(new_quantity, bool) or not isinstance(new_quantity, int):
        raise ValueError(f"Stock quantity must be a whole number, got {new_quantity!r}")

    locked = ProductVariant.objects.select_for_update().get(pk=variant.pk)
    previous = locked.inventory_quantity
    if previous == new_quantity:
        variant.inventory_quantity = new_quantity
        return None

    locked.inventory_quantity = new_quantity
    locked.save(update_fields=["inventory_quantity", "updated_at"])
    movement = InventoryMovement.objects.create(
        shop_id=locked.shop_id,
        variant=locked,
        previous_quantity=previous,
        new_quantity=new_quantity,
        delta=new_quantity - previous,
        source=source,
        webhook_event=webhook_event,
    )
    variant.inventory_quantity = new_quantity
    logger.info(
        "Stock change variant=%s %s → %s (%s)", locked.pk, previous, new_quantity, source
    )
    # Same transaction, variant still locked: an alert opens or resolves with the
    # change and rolls back with it (V2-09).
    evaluate_stock_alerts(locked)
    return movement
