"""Targeted inventory-level synchronization (V2-07).

``inventory_levels/update`` updates only the affected variant instead of
re-syncing the whole catalog.

Shopify stock lives per location. The webhook's ``available`` is the
quantity at *one* location, while ``ProductVariant.inventory_quantity`` is the
total over all locations. So the handler asks Shopify for the inventory
item's total (one small GraphQL query). The same query also tells us which
variant the item belongs to when we don't know the item locally yet.
"""

import logging
from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils.dateparse import parse_datetime

from apps.inventory.models import InventoryMovement
from apps.inventory.services import record_stock_change
from apps.products.models import ProductVariant
from apps.shopify.client import ShopifyClient

logger = logging.getLogger(__name__)

INVENTORY_ITEM_GID_PREFIX = "gid://shopify/InventoryItem/"

INVENTORY_ITEM_QUERY = """
query InventoryItemTotal($id: ID!) {
    inventoryItem(id: $id) {
        id
        variant {
            id
            inventoryQuantity
        }
    }
}
"""


class InvalidInventoryPayload(ValidationError):
    """An inventory webhook payload we cannot use. Not retried (goes to dead)."""


@dataclass(frozen=True)
class InventoryItemSnapshot:
    inventory_item_id: str
    variant_id: str | None
    inventory_quantity: int


def fetch_inventory_item(shop, inventory_item_id):
    """Total stock of one inventory item across all locations, or None if it is gone."""
    data = ShopifyClient(shop).graphql(INVENTORY_ITEM_QUERY, {"id": inventory_item_id})
    item = data.get("inventoryItem")
    if not item:
        return None
    variant = item.get("variant") or {}
    quantity = variant.get("inventoryQuantity")
    return InventoryItemSnapshot(
        inventory_item_id=item.get("id") or inventory_item_id,
        variant_id=variant.get("id"),
        inventory_quantity=int(quantity) if quantity is not None else 0,
    )


def _parse_payload(payload):
    if not isinstance(payload, dict):
        raise InvalidInventoryPayload("Inventory webhook payload must be an object.")
    item_id = payload.get("inventory_item_id")
    if isinstance(item_id, bool) or not str(item_id or "").isdecimal():
        raise InvalidInventoryPayload("inventory_item_id is missing from the webhook payload.")
    updated_at = payload.get("updated_at")
    parsed = parse_datetime(str(updated_at).replace("Z", "+00:00")) if updated_at else None
    if updated_at and parsed is None:
        raise InvalidInventoryPayload(f"Invalid inventory level updated_at: {updated_at!r}.")
    return f"{INVENTORY_ITEM_GID_PREFIX}{item_id}", parsed


def _result(action, item_id, **extra):
    return {"action": action, "inventory_item": item_id, **extra}


def sync_inventory_level(event):
    """Apply one inventory_levels/update event to the affected variant only."""
    item_id, level_updated_at = _parse_payload(event.payload)
    shop = event.shop

    with transaction.atomic():
        # Lock before fetching: a concurrent event for the same item waits, then
        # reads a newer total from Shopify, so the latest state always wins.
        variant = (
            ProductVariant.objects.select_for_update()
            .filter(shop=shop, shopify_inventory_item_id=item_id)
            .first()
        )

        if variant is not None:
            if variant.is_deleted:
                logger.info("Ignoring inventory update for deleted variant %s", variant.pk)
                return _result("skipped_deleted", item_id, variant=variant.pk)
            if (
                level_updated_at
                and variant.shopify_inventory_updated_at
                and level_updated_at < variant.shopify_inventory_updated_at
            ):
                logger.info(
                    "Skipping stale inventory update for %s (%s < %s)",
                    item_id,
                    level_updated_at,
                    variant.shopify_inventory_updated_at,
                )
                return _result("skipped_stale", item_id, variant=variant.pk)

        snapshot = fetch_inventory_item(shop, item_id)
        if snapshot is None:
            logger.info("Inventory item %s no longer exists in Shopify", item_id)
            return _result("skipped_missing_in_shopify", item_id)

        if variant is None:
            # Item not known locally: find the variant Shopify says it belongs to.
            variant = (
                ProductVariant.objects.select_for_update()
                .filter(shop=shop, shopify_variant_id=snapshot.variant_id)
                .first()
                if snapshot.variant_id
                else None
            )
            if variant is None:
                logger.warning(
                    "Inventory item %s (variant %s) is not synced yet; skipping. "
                    "products/create or the next sync will bring it in.",
                    item_id,
                    snapshot.variant_id,
                )
                return _result("skipped_unknown_variant", item_id, variant=snapshot.variant_id)
            if variant.is_deleted:
                return _result("skipped_deleted", item_id, variant=variant.pk)
            variant.shopify_inventory_item_id = item_id
            variant.save(update_fields=["shopify_inventory_item_id", "updated_at"])

        movement = record_stock_change(
            variant,
            snapshot.inventory_quantity,
            source=InventoryMovement.Source.WEBHOOK,
            webhook_event=event,
        )
        if level_updated_at and (
            variant.shopify_inventory_updated_at is None
            or level_updated_at > variant.shopify_inventory_updated_at
        ):
            ProductVariant.objects.filter(pk=variant.pk).update(
                shopify_inventory_updated_at=level_updated_at
            )

    return _result(
        "updated" if movement else "unchanged",
        item_id,
        variant=variant.pk,
        inventory_quantity=snapshot.inventory_quantity,
    )
