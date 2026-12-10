from celery import shared_task

from apps.shopify.services.reconciliation import reconcile_inventory
from apps.shopify.services.webhook_subscriptions import sync_all_shops
from apps.shops.models import Shop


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
def reconcile_inventory_shop(shop_id):
    shop = Shop.objects.filter(pk=shop_id, is_active=True).first()
    if shop is None:
        return  # shop was uninstalled since the job was queued
    reconcile_inventory(shop)  # stores a ReconciliationRun, never raises for Shopify errors
