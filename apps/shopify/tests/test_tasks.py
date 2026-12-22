"""Scheduled Shopify tasks (V2-14)."""

from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.test import TestCase
from django.utils import timezone

from apps.orders.models import Order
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

        reconcile.assert_called_once_with(shop, trigger="scheduled", actor=None)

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


class RetentionTaskTests(TestCase):
    def test_retention_runs_daily_from_beat(self):
        entry = settings.CELERY_BEAT_SCHEDULE["customer-data-retention-daily"]
        self.assertEqual(entry["task"], "shopify.apply_customer_data_retention")

    @patch("apps.shopify.tasks.apply_retention")
    def test_task_runs_the_retention_service(self, apply_retention):
        apply_retention.return_value = {"orders": 2, "payloads": 3, "exports": 1}

        result = tasks.apply_customer_data_retention.delay().get()

        apply_retention.assert_called_once_with()
        self.assertEqual(result, {"orders": 2, "payloads": 3, "exports": 1})

    def test_task_anonymises_old_orders(self):
        shop = Shop.objects.create(name="Retention", domain="retention.myshopify.com")
        old = Order.objects.create(
            shop=shop, shopify_order_id="1", customer_email="old@example.com",
            currency="EUR", total="10.00",
        )
        Order.objects.filter(pk=old.pk).update(
            shopify_created_at=timezone.now() - timedelta(days=400)
        )

        tasks.apply_customer_data_retention.delay()

        old.refresh_from_db()
        self.assertEqual(old.customer_email, "")
