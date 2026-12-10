"""Shop lifecycle: health checks, disconnecting and memberships.

Every change here is written to the audit trail (V2-20).
"""

import logging

from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils import timezone

from apps.audit import services as audit
from apps.notifications.services import notify_shop_connection_error, notify_shop_uninstalled

from .models import Shop, ShopMembership

logger = logging.getLogger(__name__)

_MAX_ERROR_LENGTH = 500


def _connection_state(shop):
    return {
        "connection_status": shop.shopify_connection_status,
        "has_token": bool(shop.shopify_access_token),
    }


def check_shop_connection(shop, client=None, *, actor=None):
    """Call Shopify for ``shop`` and record the resulting health state.

    Returns the Shopify ``shop`` payload on success. Re-raises the original
    ``ShopifyAPIError`` / ``ImproperlyConfigured`` after recording the error so
    callers can map it to an HTTP status.
    """

    from apps.shopify.client import ShopifyAPIError, ShopifyClient

    before = _connection_state(shop)
    try:
        client = client or ShopifyClient(shop=shop)
        shopify_shop = client.test_connection()
    except (ShopifyAPIError, ImproperlyConfigured) as error:
        _record_status(shop, Shop.ShopifyConnectionStatus.ERROR, str(error))
        _audit_connection_test(shop, actor, before, succeeded=False)
        notify_shop_connection_error(shop, error)
        logger.warning("Shopify health check failed: shop=%s", shop.domain)
        raise

    _record_status(shop, Shop.ShopifyConnectionStatus.CONNECTED, "")
    _audit_connection_test(shop, actor, before, succeeded=True)
    if before["connection_status"] != Shop.ShopifyConnectionStatus.CONNECTED:
        _sync_subscriptions_on_connect(shop, client, actor)
    return shopify_shop


def _sync_subscriptions_on_connect(shop, client, actor):
    """A shop that just became connected gets its webhook subscriptions (V2-16).

    Best effort: the connection itself worked, so a failure here is logged and
    left to the next sync (command, API or the daily job).
    """
    from apps.shopify.services.webhook_subscriptions import sync_subscriptions

    try:
        sync_subscriptions(shop, client=client, actor=actor)
    except ImproperlyConfigured as error:
        logger.warning("Webhook subscriptions not synced for shop %s: %s", shop.pk, error)
    except Exception:
        logger.exception("Webhook subscription sync failed for shop %s", shop.pk)


def _audit_connection_test(shop, actor, before, *, succeeded):
    audit.record(
        audit.Action.SHOP_CONNECTION_TESTED,
        actor=actor,
        shop=shop,
        entity=shop,
        before=before,
        after={**_connection_state(shop), "succeeded": succeeded},
    )


@transaction.atomic
def disconnect_shop(shop, *, actor=None):
    """Forget stored credentials. Data already synced is kept."""

    before = _connection_state(shop)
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
    audit.record(
        audit.Action.SHOP_DISCONNECTED,
        actor=actor,
        shop=shop,
        entity=shop,
        before=before,
        after=_connection_state(shop),
    )
    logger.info("Shop disconnected from Shopify: shop=%s", shop.domain)
    return shop


@transaction.atomic
def uninstall_shop(shop):
    """``app/uninstalled``: the shop removed our app (V2-16).

    The shop becomes inactive and disconnected, so the receiver rejects its new
    webhooks and the worker stops processing its queued ones. Synced data is
    kept. Reactivate it in the admin and test the connection to reconnect.
    """
    from apps.shopify.services.webhook_subscriptions import mark_uninstalled

    shop = Shop.objects.select_for_update().get(pk=shop.pk)
    before = {"is_active": shop.is_active, **_connection_state(shop)}
    shop.is_active = False
    shop.shopify_access_token = ""
    shop.shopify_token_expires_at = None
    shop.shopify_connection_status = Shop.ShopifyConnectionStatus.DISCONNECTED
    shop.shopify_last_error = "App uninstalled in Shopify."
    shop.save(
        update_fields=[
            "is_active",
            "shopify_access_token",
            "shopify_token_expires_at",
            "shopify_connection_status",
            "shopify_last_error",
            "updated_at",
        ]
    )
    mark_uninstalled(shop)
    audit.record(
        audit.Action.SHOP_UNINSTALLED,
        shop=shop,
        entity=shop,
        before=before,
        after={"is_active": shop.is_active, **_connection_state(shop)},
    )
    notify_shop_uninstalled(shop)
    logger.warning("Shopify app uninstalled: shop=%s is now inactive", shop.domain)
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


# --------------------------------------------------
# Memberships
# --------------------------------------------------


def _membership_state(membership):
    return {
        "shop_id": membership.shop_id,
        "user_id": membership.user_id,
        "username": membership.user.get_username() if membership.user_id else None,
        "role": membership.role,
    }


@transaction.atomic
def save_membership(membership, *, actor=None):
    """Create or change a membership (user, shop, role) and audit it.

    A save that changes nothing writes no audit entry.
    """
    previous = None
    if membership.pk:
        previous = ShopMembership.objects.select_related("user").filter(pk=membership.pk).first()

    before = _membership_state(previous) if previous else None
    membership.save()
    after = _membership_state(membership)

    if previous is None:
        action = audit.Action.MEMBERSHIP_ADDED
    elif before == after:
        return membership
    else:
        action = audit.Action.MEMBERSHIP_ROLE_CHANGED
        before, after = audit.changes(before, after)

    audit.record(
        action,
        actor=actor,
        shop=membership.shop,
        entity=membership,
        before=before,
        after=after,
    )
    return membership


@transaction.atomic
def remove_membership(membership, *, actor=None):
    """Delete a membership and audit it."""
    before = _membership_state(membership)
    shop, pk = membership.shop, membership.pk
    membership.delete()
    audit.record(
        audit.Action.MEMBERSHIP_REMOVED,
        actor=actor,
        shop=shop,
        entity_type=ShopMembership._meta.label_lower,
        entity_id=pk,
        before=before,
        after=None,
    )
