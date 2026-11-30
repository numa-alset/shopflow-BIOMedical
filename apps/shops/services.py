"""Shop connection lifecycle: health checks and disconnecting."""

import logging

from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone

from .models import Shop


logger = logging.getLogger(__name__)

_MAX_ERROR_LENGTH = 500


def check_shop_connection(shop, client=None):
    """Call Shopify for ``shop`` and record the resulting health state.

    Returns the Shopify ``shop`` payload on success. Re-raises the original
    ``ShopifyAPIError`` / ``ImproperlyConfigured`` after recording the error so
    callers can map it to an HTTP status.
    """

    from apps.shopify.client import ShopifyAPIError, ShopifyClient

    try:
        client = client or ShopifyClient(shop=shop)
        shopify_shop = client.test_connection()
    except (ShopifyAPIError, ImproperlyConfigured) as error:
        _record_status(shop, Shop.ShopifyConnectionStatus.ERROR, str(error))
        logger.warning("Shopify health check failed: shop=%s", shop.domain)
        raise

    _record_status(shop, Shop.ShopifyConnectionStatus.CONNECTED, "")
    return shopify_shop


def disconnect_shop(shop):
    """Forget stored credentials. Data already synced is kept."""

    shop.shopify_access_token = ""
    shop.shopify_token_expires_at = None
    shop.shopify_connection_status = Shop.ShopifyConnectionStatus.DISCONNECTED
    shop.shopify_last_error = ""
    shop.save(
        update_fields=[
            "shopify_access_token",
            "shopify_token_expires_at",
            "shopify_connection_status",
            "shopify_last_error",
            "updated_at",
        ]
    )
    logger.info("Shop disconnected from Shopify: shop=%s", shop.domain)
    return shop


def _record_status(shop, status, error_message):
    shop.shopify_connection_status = status
    shop.shopify_last_error = error_message[:_MAX_ERROR_LENGTH]
    shop.shopify_last_checked_at = timezone.now()
    shop.save(
        update_fields=[
            "shopify_connection_status",
            "shopify_last_error",
            "shopify_last_checked_at",
            "updated_at",
        ]
    )
