"""Soft deletion of products deleted in Shopify (V2-06)."""

import logging

from django.db import transaction
from django.utils import timezone

from apps.inventory.alerts import resolve_alerts_for_deleted_variants
from apps.products.models import Product

logger = logging.getLogger(__name__)

SLUG_MAX_LENGTH = Product._meta.get_field("slug").max_length


def freed_slug(product):
    """A slug that no longer blocks the handle: Shopify lets new products reuse it."""
    suffix = f"-deleted-{product.pk}"
    return f"{product.slug[: SLUG_MAX_LENGTH - len(suffix)]}{suffix}"


@transaction.atomic
def soft_delete_product(shop, shopify_product_id, *, deleted_at=None):
    """Mark a product and its variants deleted. Rows stay for order history.

    Returns a dict with ``action`` = ``deleted`` | ``already_deleted`` | ``not_found``.
    Running it again for the same product changes nothing.
    """
    product = (
        Product.objects.select_for_update()
        .filter(shop=shop, shopify_product_id=shopify_product_id)
        .first()
    )
    if product is None:
        logger.info("products/delete for unknown product %s, nothing to do", shopify_product_id)
        return {"action": "not_found", "product": shopify_product_id, "variants_deleted": 0}
    if product.is_deleted:
        return {"action": "already_deleted", "product": shopify_product_id, "variants_deleted": 0}

    deleted_at = deleted_at or timezone.now()
    product.is_deleted = True
    product.deleted_at = deleted_at
    product.slug = freed_slug(product)
    product.save(update_fields=["is_deleted", "deleted_at", "slug", "updated_at"])

    alive_variants = product.variants.alive()
    variant_ids = list(alive_variants.values_list("pk", flat=True))
    variants_deleted = alive_variants.update(
        is_deleted=True, deleted_at=deleted_at, updated_at=deleted_at
    )
    resolve_alerts_for_deleted_variants(variant_ids, now=deleted_at)
    logger.info(
        "Soft-deleted product %s and %s variant(s)", shopify_product_id, variants_deleted
    )
    return {
        "action": "deleted",
        "product": shopify_product_id,
        "variants_deleted": variants_deleted,
    }
