from django.db import transaction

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
) -> ProductVariant:
    """
    Update the ERP-managed minimum stock for a Shopify variant.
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

    variant.minimum_stock = minimum_stock
    variant.save(update_fields=["minimum_stock", "updated_at"])

    return variant
