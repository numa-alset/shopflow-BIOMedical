"""Scheduled Shopify tasks (V2-14)."""

from unittest.mock import patch

from django.test import TestCase

from apps.shopify import tasks
from apps.shops.models import Shop

CONNECTED = Shop.ShopifyConnectionStatus.CONNECTED


class ReconciliationTaskTests(TestCase):
    @patch("apps.shopify.tasks.reconcile_inventory_shop.delay")
    def test_fan_out_sends_one_task_per_active_connected_shop(self, delay):
        connected = Shop.objects.create(
            name="A", domain="a-task.myshopify.com", shopify_connection_status=CONNECTED
        )
        Shop.objects.create(name="B", domain="b-task.myshopify.com")
        Shop.objects.create(
            name="C", domain="c-task.myshopify.com",
            shopify_connection_status=CONNECTED, is_active=False,
        )

        tasks.reconcile_inventory_all()

        delay.assert_called_once_with(connected.pk)

    @patch("apps.shopify.tasks.reconcile_inventory")
    def test_per_shop_task_runs_the_service(self, reconcile):
        shop = Shop.objects.create(name="A", domain="d-task.myshopify.com")

        tasks.reconcile_inventory_shop.delay(shop.pk)

        reconcile.assert_called_once_with(shop)

    @patch("apps.shopify.tasks.reconcile_inventory")
    def test_per_shop_task_skips_an_uninstalled_shop(self, reconcile):
        shop = Shop.objects.create(name="A", domain="e-task.myshopify.com", is_active=False)

        tasks.reconcile_inventory_shop(shop.pk)
        tasks.reconcile_inventory_shop(999999)

        reconcile.assert_not_called()


class SubscriptionTaskTests(TestCase):
    @patch("apps.shopify.tasks.sync_all_shops")
    def test_daily_sync_calls_the_service(self, sync_all_shops):
        tasks.sync_webhook_subscriptions_all.delay()

        sync_all_shops.assert_called_once_with()
