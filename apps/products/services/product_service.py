from django.db import transaction

from apps.audit import services as audit
from apps.inventory.alerts import evaluate_stock_alerts
from apps.products.models import ProductVariant


class ProductVariantNotFoundError(Exception):
    pass


class InvalidMinimumStockError(Exception):
    pass


@transaction.atomic
def update_variant_minimum_stock(
    variant_id: int,
    minimum_stock: int | None,
    shop_id: int | None = None,
    *,
    actor=None,
) -> ProductVariant:
    """
    Update the ERP-managed minimum stock for a Shopify variant.

    A real change is audited (V2-20); ``actor`` is the user who made it.
    """

    if minimum_stock is not None and minimum_stock < 0:
        raise InvalidMinimumStockError("Minimum stock cannot be negative.")

    # Deleted variants are not part of the catalog any more.
    variants = ProductVariant.objects.alive().select_for_update().filter(id=variant_id)
    if shop_id is not None:
        variants = variants.filter(shop_id=shop_id)
    variant = variants.first()

    if variant is None:
        raise ProductVariantNotFoundError("Product variant not found.")

    previous = variant.minimum_stock
    if previous == minimum_stock:
        return variant

    variant.minimum_stock = minimum_stock
    variant.save(update_fields=["minimum_stock", "updated_at"])
    # The variant is locked above; a new minimum can open or resolve an alert (V2-09).
    evaluate_stock_alerts(variant)

    audit.record(
        audit.Action.MINIMUM_STOCK_CHANGED,
        actor=actor,
        shop=variant.shop,
        entity=variant,
        before={"minimum_stock": previous},
        after={"minimum_stock": minimum_stock},
    )
    return variant
