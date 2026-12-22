"""Adding stores and keeping catalogs in sync (V2-37)."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase, override_settings
from rest_framework.test import APITestCase

from apps.audit.models import AuditLog
from apps.shopify.tasks import sync_catalog_all, sync_catalog_shop

from .models import Shop, ShopMembership
from .services import create_shop

URL = "/api/shops/"
CHECK = "apps.shops.services.check_shop_connection"
QUEUE = "apps.shopify.tasks.sync_catalog_shop.delay"
ORDER_QUEUE = "apps.shopify.tasks.sync_orders_shop.delay"


def connect(shop, actor=None):
    shop.shopify_connection_status = Shop.ShopifyConnectionStatus.CONNECTED
    shop.save(update_fields=["shopify_connection_status"])
    return {"name": shop.name}


class AddStoreApiTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.staff = User.objects.create(username="boss", is_staff=True)
        self.member = User.objects.create(username="member")

    @patch(CHECK, side_effect=connect)
    def test_staff_adds_a_store_and_becomes_owner(self, check):
        self.client.force_authenticate(self.staff)

        response = self.client.post(URL, {"name": "Nordlicht B", "domain": "nordlicht-b"})

        self.assertEqual(response.status_code, 201, response.data)
        shop = Shop.objects.get(domain="nordlicht-b.myshopify.com")
        self.assertEqual(response.data["shop"]["id"], shop.pk)
        self.assertEqual(response.data["shop"]["role"], "owner")
        self.assertTrue(response.data["catalog_sync_queued"])
        self.assertEqual(response.data["connection_error"], "")
        self.assertTrue(
            ShopMembership.objects.filter(shop=shop, user=self.staff, role="owner").exists()
        )
        self.assertTrue(AuditLog.objects.filter(shop=shop, action="shop.created").exists())
        self.assertTrue(AuditLog.objects.filter(shop=shop, action="membership.added").exists())
        check.assert_called_once()
        # The new store shows up in the shop selector.
        listed = self.client.get(URL).data
        self.assertIn(shop.pk, [item["id"] for item in listed])

    @patch(CHECK)
    def test_failed_connection_keeps_the_store_with_the_reason(self, check):
        def fail(shop, actor=None):
            shop.shopify_connection_status = Shop.ShopifyConnectionStatus.ERROR
            shop.shopify_last_error = "App not installed"
            shop.save()
            raise ImproperlyConfigured("App not installed")

        check.side_effect = fail
        self.client.force_authenticate(self.staff)

        response = self.client.post(URL, {"domain": "nordlicht-c.myshopify.com"})

        self.assertEqual(response.status_code, 201)
        self.assertFalse(response.data["catalog_sync_queued"])
        self.assertEqual(response.data["connection_error"], "App not installed")
        self.assertEqual(response.data["shop"]["connection_status"], "error")
        self.assertEqual(response.data["shop"]["name"], "nordlicht-c.myshopify.com")

    @patch(CHECK, side_effect=connect)
    def test_duplicates_and_invalid_domains_are_rejected(self, check):
        Shop.objects.create(name="A", domain="taken.myshopify.com")
        self.client.force_authenticate(self.staff)

        duplicate = self.client.post(URL, {"domain": "https://taken.myshopify.com/"})
        self.assertEqual(duplicate.status_code, 400)
        self.assertEqual(self.client.post(URL, {"domain": "not a shop!"}).status_code, 400)
        self.assertEqual(Shop.objects.count(), 1)
        check.assert_not_called()

    def test_only_staff_can_add_stores(self):
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.post(URL, {"domain": "x"}).status_code, 403)
        self.client.force_authenticate(None)
        self.assertEqual(self.client.post(URL, {"domain": "x"}).status_code, 401)
        self.assertFalse(Shop.objects.exists())

    def test_me_tells_the_ui_who_may_add_stores(self):
        self.client.force_authenticate(self.staff)
        self.assertTrue(self.client.get(f"{URL}me/").data["can_add_shops"])
        self.client.force_authenticate(self.member)
        data = self.client.get(f"{URL}me/").data
        self.assertEqual(data["username"], "member")
        self.assertFalse(data["can_add_shops"])


class ConnectQueuesCatalogSyncTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create(username="owner", is_staff=True)

    @patch(ORDER_QUEUE)
    @patch(QUEUE)
    def test_becoming_connected_queues_the_first_catalog_and_order_sync(self, delay, orders):
        from .services import check_shop_connection

        shop = Shop.objects.create(name="S", domain="queue.myshopify.com")
        client = type("Client", (), {"test_connection": lambda self: {"name": "S"}})()

        with patch("apps.shops.services._sync_subscriptions_on_connect"):
            with self.captureOnCommitCallbacks(execute=True):
                check_shop_connection(shop, client=client, actor=self.owner)
            delay.assert_called_once_with(shop.pk, actor_id=self.owner.pk)
            orders.assert_called_once_with(shop.pk, actor_id=self.owner.pk)

            # Already connected: testing again queues nothing.
            delay.reset_mock()
            orders.reset_mock()
            with self.captureOnCommitCallbacks(execute=True):
                check_shop_connection(shop, client=client, actor=self.owner)
            delay.assert_not_called()
            orders.assert_not_called()

    @patch(QUEUE, side_effect=ConnectionError("redis down"))
    def test_broker_down_does_not_fail_adding_a_store(self, delay):
        with patch(CHECK) as check:
            def connected(shop, actor=None):
                from .services import queue_catalog_sync

                connect(shop)
                queue_catalog_sync(shop, actor=actor)

            check.side_effect = connected
            with self.captureOnCommitCallbacks(execute=True):
                shop, queued = create_shop(name="S", domain="down", owner=self.owner)

        self.assertTrue(queued)
        delay.assert_called_once()
        self.assertEqual(shop.domain, "down.myshopify.com")


@override_settings(CELERY_TASK_ALWAYS_EAGER=False)
class CatalogSyncTaskTests(TestCase):
    def setUp(self):
        self.connected = Shop.objects.create(
            name="C", domain="c.myshopify.com",
            shopify_connection_status=Shop.ShopifyConnectionStatus.CONNECTED,
        )
        self.disconnected = Shop.objects.create(name="D", domain="d.myshopify.com")
        self.inactive = Shop.objects.create(
            name="I", domain="i.myshopify.com", is_active=False,
            shopify_connection_status=Shop.ShopifyConnectionStatus.CONNECTED,
        )

    @patch(QUEUE)
    def test_nightly_job_fans_out_to_connected_active_shops(self, delay):
        sync_catalog_all()
        delay.assert_called_once_with(self.connected.pk)

    @patch("apps.inventory.alerts.refresh_shop_alerts", return_value={"opened": 1, "resolved": 0})
    @patch("apps.shopify.services.product_sync.sync_products", return_value={"success": True})
    def test_scheduled_run_syncs_and_refreshes_alerts(self, sync, refresh):
        result = sync_catalog_shop(self.connected.pk)

        sync.assert_called_once_with(shop=self.connected)
        refresh.assert_called_once_with(self.connected)
        self.assertEqual(result["alerts"], {"opened": 1, "resolved": 0})
        self.assertFalse(AuditLog.objects.filter(action="catalog.sync").exists())

    @patch("apps.inventory.alerts.refresh_shop_alerts", return_value={"opened": 0, "resolved": 0})
    @patch("apps.shopify.services.product_sync.sync_products", return_value={"success": True})
    def test_run_started_by_a_person_is_audited(self, sync, refresh):
        user = get_user_model().objects.create(username="admin")

        sync_catalog_shop(self.connected.pk, actor_id=user.pk)

        entry = AuditLog.objects.get(action="catalog.sync")
        self.assertEqual(entry.actor_id, user.pk)

    @patch("apps.shopify.services.product_sync.sync_products")
    def test_inactive_shop_is_skipped(self, sync):
        self.assertIsNone(sync_catalog_shop(self.inactive.pk))
        sync.assert_not_called()

    def test_nightly_catalog_sync_is_scheduled_before_reconciliation(self):
        from django.conf import settings

        schedule = settings.CELERY_BEAT_SCHEDULE
        self.assertEqual(schedule["catalog-sync-nightly"]["task"], "shopify.sync_catalog_all")
        catalog = schedule["catalog-sync-nightly"]["schedule"]
        recon = schedule["inventory-reconciliation-nightly"]["schedule"]
        self.assertLess(
            (min(catalog.hour), min(catalog.minute)), (min(recon.hour), min(recon.minute))
        )


class ShopScopingCheckTests(TestCase):
    def test_passes_on_scoped_data_and_fails_on_rows_without_a_shop(self):
        from io import StringIO

        from django.core.management import call_command
        from django.core.management.base import CommandError

        from apps.products.models import Product

        shop = Shop.objects.create(name="S", domain="scoped.myshopify.com")
        Product.objects.create(shop=shop, shopify_product_id="p1", name="A", slug="a")
        from apps.shopify.models import ShopifyWebhookEvent

        # A redacted shop's own shop/redact event is detached on purpose.
        ShopifyWebhookEvent.objects.create(
            webhook_id="redact", topic="shop/redact", shop_domain="gone.myshopify.com", payload={}
        )
        call_command("check_shop_scoping", stdout=StringIO())

        Product.objects.create(shopify_product_id="p2", name="B", slug="b")
        with self.assertRaisesMessage(CommandError, "products.Product: 1 row(s)"):
            call_command("check_shop_scoping", stdout=StringIO())
