import logging

from django.db import transaction
from django.utils import timezone

from apps.inventory.models import InventoryMovement
from apps.products.models import Product
from apps.shopify.constants import (
    APP_UNINSTALLED_TOPIC,
    CUSTOMERS_DATA_REQUEST_TOPIC,
    CUSTOMERS_REDACT_TOPIC,
    INVENTORY_LEVELS_UPDATE_TOPIC,
    ORDERS_CREATE_TOPIC,
    PRODUCT_CREATE_TOPIC,
    PRODUCT_DELETE_TOPIC,
    PRODUCT_UPDATE_TOPIC,
    SHOP_REDACT_TOPIC,
)
from apps.shopify.services.inventory_sync import sync_inventory_level
from apps.shopify.services.order_sync import OrderSyncService
from apps.shopify.services.privacy import (
    handle_customers_data_request,
    handle_customers_redact,
    handle_shop_redact,
)
from apps.shopify.services.product_deletion import soft_delete_product
from apps.shopify.services.product_payloads import (
    product_from_graphql,
    product_reference_from_webhook,
)
from apps.shopify.services.product_sync import (
    ProductSyncService,
    get_shopify_product,
)
from apps.shopify.services.retry_policy import is_retryable
from apps.shopify.webhooks.errors import (
    NonRetryableWebhookError,
    ShopifyWebhookProcessingError,
)

logger = logging.getLogger(__name__)

__all__ = [
    "NonRetryableWebhookError",
    "ShopifyWebhookProcessingError",
    "process_webhook_event",
]


def process_webhook_event(event):
    """
    Central dispatcher for Shopify webhook events.
    """

    logger.info(
        "Processing Shopify webhook: event_id=%s topic=%s",
        event.id,
        event.topic,
    )

    try:
        if event.shop_id is None:
            raise NonRetryableWebhookError("Webhook event is not associated with a shop.")

        # GDPR topics must work after uninstall (V2-29); everything else needs an active shop.
        if event.topic == CUSTOMERS_DATA_REQUEST_TOPIC:
            return handle_customers_data_request(event)

        elif event.topic == CUSTOMERS_REDACT_TOPIC:
            return handle_customers_redact(event)

        elif event.topic == SHOP_REDACT_TOPIC:
            return handle_shop_redact(event)

        if not event.shop.is_active:
            raise NonRetryableWebhookError(
                "Webhook event is not associated with an active shop."
            )

        if event.topic == PRODUCT_CREATE_TOPIC:
            return handle_product_create(event)

        elif event.topic == PRODUCT_UPDATE_TOPIC:
            return handle_product_update(event)

        elif event.topic == PRODUCT_DELETE_TOPIC:
            return handle_product_delete(event)

        elif event.topic == INVENTORY_LEVELS_UPDATE_TOPIC:
            return handle_inventory_update(event)

        elif event.topic == ORDERS_CREATE_TOPIC:
            return handle_order_create(event)

        elif event.topic == APP_UNINSTALLED_TOPIC:
            return handle_app_uninstalled(event)

        else:
            raise NonRetryableWebhookError(
                f"Unsupported Shopify webhook topic: {event.topic}"
            )

    except Exception as error:
        logger.exception(
            "Failed to process Shopify webhook event %s",
            event.id,
        )

        error_class = (
            ShopifyWebhookProcessingError
            if is_retryable(error)
            else NonRetryableWebhookError
        )
        raise error_class(f"Event {event.id} failed: {error}") from error


def handle_app_uninstalled(event):
    """app/uninstalled: deactivate and disconnect the shop (V2-16).

    Its other queued events then fail as non-retryable (inactive shop) instead
    of calling Shopify with a revoked token.
    """
    from apps.shops.services import uninstall_shop

    shop = uninstall_shop(event.shop)
    event.shop = shop
    return {"action": "uninstalled", "shop": shop.pk}


def handle_order_create(event):
    """
    Handle a newly created Shopify order.
    """

    logger.info(
        "Synchronizing Shopify order from webhook event %s",
        event.id,
    )

    service = OrderSyncService(shop=event.shop)

    order = service.sync_order(event.payload)

    logger.info(
        "Shopify order synchronized successfully: %s",
        order.shopify_order_id,
    )

    return order


def handle_product_create(event):
    """products/create. A product we already have is updated instead (idempotent)."""
    return _sync_product_from_webhook(event)


def handle_product_update(event):
    """products/update, also sent when variants change. A product we don't have
    yet (its create event was lost or is still queued) is created."""
    return _sync_product_from_webhook(event)


def _sync_product_from_webhook(event):
    """Fetch the latest product from Shopify and store it.

    The webhook payload only supplies the product ID and ``updated_at``; the
    full product (all variants, current stock) comes from the GraphQL API so
    the latest Shopify state always wins.
    """
    reference = product_reference_from_webhook(event.payload)

    with transaction.atomic():
        # Lock the local product (if it exists) *before* fetching it. A concurrent
        # event for the same product waits here, then fetches a newer copy, so the
        # latest Shopify state always wins, even when updatedAt does not change
        # (inventory-only changes). New products have no row to lock; the unique
        # constraint on (shop, shopify_product_id) covers that case.
        existing = (
            Product.objects.select_for_update()
            .filter(shop=event.shop, shopify_product_id=reference.shopify_id)
            .only("pk", "shopify_updated_at")
            .first()
        )

        if (
            existing
            and reference.updated_at
            and existing.shopify_updated_at
            and reference.updated_at < existing.shopify_updated_at
        ):
            # An older delivery (out of order or replayed): no need to ask Shopify.
            logger.info(
                "Skipping stale %s for %s (webhook %s < stored %s)",
                event.topic,
                reference.shopify_id,
                reference.updated_at,
                existing.shopify_updated_at,
            )
            return {"action": "skipped_stale", "product": reference.shopify_id}

        logger.info("Retrieving latest Shopify product: %s", reference.shopify_id)
        read_at = timezone.now()
        shopify_product = get_shopify_product(reference.shopify_id, shop=event.shop)

        if not shopify_product:
            # Deleted in Shopify after this event was sent; products/delete handles it.
            logger.info(
                "Shopify product %s no longer exists, skipping %s",
                reference.shopify_id,
                event.topic,
            )
            return {
                "action": "skipped_missing_in_shopify",
                "product": reference.shopify_id,
            }

        result = ProductSyncService(
            shop=event.shop,
            stock_source=InventoryMovement.Source.WEBHOOK,
            webhook_event=event,
        ).sync_product_data(
            product_from_graphql(shopify_product),
            read_at=read_at,
        )

    if result["skipped_stale"]:
        action = "skipped_stale"
    else:
        action = "created" if result["product_created"] else "updated"

    logger.info("Product %s %s: %s", reference.shopify_id, action, result)
    return {"action": action, "product": reference.shopify_id, **result}


def handle_product_delete(event):
    """products/delete: soft-delete the product and its variants (V2-06).

    The payload only carries the product ID. Order lines keep their snapshot and
    their variant link; a later create/update for the same product restores it.
    """
    reference = product_reference_from_webhook(event.payload)
    return soft_delete_product(event.shop, reference.shopify_id)


def handle_inventory_update(event):
    """inventory_levels/update: update only the affected variant (V2-07)."""
    result = sync_inventory_level(event)
    logger.info("Inventory update for %s: %s", result["inventory_item"], result["action"])
    return result
