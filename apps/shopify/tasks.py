import logging

from celery import shared_task

from apps.shopify.services import webhook_events
from apps.shopify.services.privacy import apply_retention
from apps.shopify.services.reconciliation import reconcile_inventory
from apps.shopify.services.webhook_dispatch import enqueue_event
from apps.shopify.services.webhook_subscriptions import sync_all_shops
from apps.shopify.services.webhook_worker import run_claimed_event
from apps.shops.models import Shop

logger = logging.getLogger(__name__)

SKIPPED = "skipped"


@shared_task(name="shopify.process_webhook_event")
def process_webhook_event_task(event_id):
    """Process one webhook event (V2-15). Safe to receive twice.

    The claim (V2-12) is the first step: a duplicate message, an early retry alarm or
    an event another worker holds claims nothing and stops. Retries follow V2-13's
    ``next_attempt_at``, never Celery's own retry counter.
    """
    event = webhook_events.claim_event(event_id)
    if event is None:
        logger.info("Webhook event %s not claimable, skipped", event_id)
        return SKIPPED
    return run_claimed_event(event)


@shared_task(name="shopify.requeue_due_events")
def requeue_due_events():
    """Sweeper (V2-15, every minute): re-send messages for due events that may have lost
    theirs (broker down when they arrived, a lost retry alarm, a worker that died)."""
    event_ids = webhook_events.due_event_ids()
    for event_id in event_ids:
        enqueue_event(event_id)
    if event_ids:
        logger.info("Sweeper re-sent %s webhook event(s)", len(event_ids))
    return len(event_ids)


@shared_task(name="shopify.sync_webhook_subscriptions_all")
def sync_webhook_subscriptions_all():
    sync_all_shops()  # already continues past a failing shop


@shared_task(name="shopify.reconcile_inventory_all")
def reconcile_inventory_all():
    # Fan out: one task per shop, so one big shop doesn't delay the others.
    shop_ids = Shop.objects.filter(
        is_active=True,
        shopify_connection_status=Shop.ShopifyConnectionStatus.CONNECTED,
    ).values_list("pk", flat=True)
    for shop_id in shop_ids:
        reconcile_inventory_shop.delay(shop_id)


@shared_task(name="shopify.reconcile_inventory_shop", soft_time_limit=1700, time_limit=1800)
def reconcile_inventory_shop(shop_id, trigger="scheduled", actor_id=None):
    """One shop's reconciliation. ``trigger="manual"`` + ``actor_id`` for "run now" (V2-19)."""
    from django.contrib.auth import get_user_model

    shop = Shop.objects.filter(pk=shop_id, is_active=True).first()
    if shop is None:
        return  # shop was uninstalled since the job was queued
    actor = get_user_model().objects.filter(pk=actor_id).first() if actor_id else None
    # Stores a ReconciliationRun, never raises for Shopify errors; manual runs are audited.
    reconcile_inventory(shop, trigger=trigger, actor=actor)


@shared_task(name="shopify.sync_catalog_all")
def sync_catalog_all():
    """Nightly catalog sync (V2-37), one task per connected shop.

    Safety net for missed products/create and products/update webhooks, and the
    path that brings in the variants reconciliation reports as unknown. Runs
    before the nightly reconciliation.
    """
    shop_ids = Shop.objects.filter(
        is_active=True,
        shopify_connection_status=Shop.ShopifyConnectionStatus.CONNECTED,
    ).values_list("pk", flat=True)
    for shop_id in shop_ids:
        sync_catalog_shop.delay(shop_id)


@shared_task(name="shopify.sync_catalog_shop", soft_time_limit=1700, time_limit=1800)
def sync_catalog_shop(shop_id, actor_id=None):
    """Full catalog sync of one shop, then open alerts for variants already low.

    ``actor_id`` set = started by a person (new store, "Sync now"): audited.
    Safe to run twice at once: each product is written under its own row lock.
    """
    from django.contrib.auth import get_user_model

    from apps.inventory.alerts import refresh_shop_alerts
    from apps.shopify.services.order_sync import link_order_items
    from apps.shopify.services.product_sync import run_manual_sync, sync_products

    shop = Shop.objects.filter(pk=shop_id, is_active=True).first()
    if shop is None:
        return None  # uninstalled or deactivated since the job was queued
    if actor_id is not None:
        actor = get_user_model().objects.filter(pk=actor_id).first()
        stats = run_manual_sync(shop, actor=actor)
    else:
        stats = sync_products(shop=shop)
    alerts = refresh_shop_alerts(shop)
    link_order_items(shop)
    logger.info(
        "Catalog sync finished for shop %s: %s (alerts %s)",
        shop.pk,
        {key: value for key, value in stats.items() if key != "failed_products"},
        alerts,
    )
    return {**stats, "alerts": alerts}


@shared_task(name="shopify.sync_orders_all")
def sync_orders_all():
    """Nightly order sync (V2-22), one task per connected shop.

    Safety net for missed orders/create and orders/updated webhooks. Runs after the
    catalog sync, so line items find their variants.
    """
    shop_ids = Shop.objects.filter(
        is_active=True,
        shopify_connection_status=Shop.ShopifyConnectionStatus.CONNECTED,
    ).values_list("pk", flat=True)
    for shop_id in shop_ids:
        sync_orders_shop.delay(shop_id)


@shared_task(name="shopify.sync_orders_shop", soft_time_limit=1700, time_limit=1800)
def sync_orders_shop(shop_id, actor_id=None):
    """Full order sync of one shop: first import, nightly, or "Sync orders now".

    ``actor_id`` set = started by a person: audited. Safe to run twice at once:
    each order is written under its own row lock.
    """
    from django.contrib.auth import get_user_model

    from apps.shopify.services.order_sync import run_manual_order_sync, sync_orders

    shop = Shop.objects.filter(pk=shop_id, is_active=True).first()
    if shop is None:
        return None  # uninstalled or deactivated since the job was queued
    if actor_id is not None:
        actor = get_user_model().objects.filter(pk=actor_id).first()
        stats = run_manual_order_sync(shop, actor=actor)
    else:
        stats = sync_orders(shop=shop)
    logger.info(
        "Order sync finished for shop %s: %s",
        shop.pk,
        {key: value for key, value in stats.items() if key != "failed_orders"},
    )
    return stats


@shared_task(name="shopify.apply_customer_data_retention")
def apply_customer_data_retention():
    """Daily GDPR retention (V2-29): anonymise old orders and payloads, clear old exports.

    Idempotent: a second run the same day changes nothing.
    """
    result = apply_retention()
    logger.info(
        "Customer data retention: %s order(s), %s payload(s), %s export(s)",
        result["orders"], result["payloads"], result["exports"],
    )
    return result
