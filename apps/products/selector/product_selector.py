"""Read-side queries for products. Every query is scoped to one shop and
leaves out soft-deleted rows (V2-06)."""

from django.db.models import F

from apps.products.models import Product, ProductVariant


def get_active_products(shop):
    return Product.objects.alive().filter(shop=shop, status="ACTIVE")


def get_product_by_id(shop, product_id: int):
    return Product.objects.alive().filter(shop=shop, id=product_id).first()


def get_variant_by_sku(shop, sku: str):
    return ProductVariant.objects.alive().filter(shop=shop, sku=sku).first()


def get_low_stock_variants(shop):
    """Variants with a configured minimum whose stock is below it (but > 0)."""
    return ProductVariant.objects.alive().filter(
        shop=shop,
        inventory_tracked=True,
        inventory_quantity__gt=0,
        minimum_stock__isnull=False,
        inventory_quantity__lt=F("minimum_stock"),
    )


def get_out_of_stock_variants(shop):
    """Tracked variants at 0 or below (oversold included). Untracked items have no stock."""
    return ProductVariant.objects.alive().filter(
        shop=shop, inventory_tracked=True, inventory_quantity__lte=0
    )


def get_oversold_variants(shop):
    """Tracked variants below 0: sold more than was in stock."""
    return ProductVariant.objects.alive().filter(
        shop=shop, inventory_tracked=True, inventory_quantity__lt=0
    )
