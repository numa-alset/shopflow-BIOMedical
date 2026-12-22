"""Management API (V2-19): permissions, shop isolation, filters and actions."""

from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APITestCase

from apps.audit.models import AuditLog
from apps.inventory.models import InventoryAlert, ReconciliationRun
from apps.notifications.events import Channel, EventType, Severity
from apps.notifications.models import Notification, NotificationRoute
from apps.products.models import Product, ProductVariant
from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus, WebhookSubscription
from apps.shops.models import Shop, ShopMembership

E = WebhookEventStatus
BASE = "/api/manage"


class ManagementAPITestCase(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.shop = Shop.objects.create(
            name="Nordlicht", domain="nordlicht.myshopify.com",
            shopify_connection_status=Shop.ShopifyConnectionStatus.CONNECTED,
        )
        self.other = Shop.objects.create(name="Other", domain="other.myshopify.com")
        self.users = {}
        for role in ("owner", "admin", "staff"):
            user = User.objects.create(username=role, email=f"{role}@example.test")
            ShopMembership.objects.create(user=user, shop=self.shop, role=role)
            self.users[role] = user
        self.users["outsider"] = User.objects.create(username="outsider")
        ShopMembership.objects.create(user=self.users["outsider"], shop=self.other, role="owner")
        self._n = 0

    def as_(self, role):
        self.client.force_authenticate(self.users[role])

    def event(self, shop=None, status=E.SUCCEEDED, topic="orders/create", **fields):
        self._n += 1
        return ShopifyWebhookEvent.objects.create(
            shop=shop or self.shop, webhook_id=f"wh-{self._n}", topic=topic,
            shop_domain=(shop or self.shop).domain, payload={"email": "kunde@example.com"},
            status=status, **fields,
        )

    def notification(self, shop=None, status=Notification.Status.FAILED, **fields):
        self._n += 1
        return Notification.objects.create(
            shop=shop or self.shop, event_type=EventType.WEBHOOK_EVENT_DEAD,
            severity=Severity.CRITICAL, channel=Channel.SLACK, title="t", body="b",
            status=status, dedupe_key=f"k{self._n}", **fields,
        )

    def ids(self, response):
        return [row["id"] for row in response.data["results"]]


class PermissionMatrixTests(ManagementAPITestCase):
    """Reads: every member. Writes and the audit log: owners and admins. Outsiders: nothing."""

    READS = [
        "webhook-events/", "webhook-events/dead/", "webhook-events/stats/", "notifications/",
        "notification-routes/", "webhook-subscriptions/", "webhook-subscriptions/health/",
        "alerts/", "reconciliation-runs/", "shop/",
    ]

    def test_members_can_read_outsiders_cannot(self):
        for path in self.READS:
            for role, expected in (("owner", 200), ("admin", 200), ("staff", 200)):
                with self.subTest(path=path, role=role):
                    self.as_(role)
                    self.assertEqual(self.client.get(f"{BASE}/{path}").status_code, expected)
            with self.subTest(path=path, role="outsider"):
                self.as_("outsider")
                response = self.client.get(f"{BASE}/{path}?shop_id={self.shop.pk}")
                self.assertEqual(response.status_code, 403)

    def test_anonymous_is_rejected(self):
        self.assertEqual(self.client.get(f"{BASE}/webhook-events/").status_code, 401)

    def test_audit_log_is_for_owners_and_admins(self):
        for role, expected in (("owner", 200), ("admin", 200), ("staff", 403)):
            with self.subTest(role=role):
                self.as_(role)
                self.assertEqual(self.client.get(f"{BASE}/audit-log/").status_code, expected)

    def test_staff_cannot_run_write_actions(self):
        dead = self.event(status=E.DEAD)
        failed = self.notification()
        self.as_("staff")
        writes = [
            ("post", f"{BASE}/webhook-events/{dead.pk}/replay/", {}),
            ("post", f"{BASE}/webhook-events/replay/", {"all_dead": True}),
            ("post", f"{BASE}/notifications/{failed.pk}/resend/", {}),
            ("put", f"{BASE}/notification-routes/{EventType.SHOP_UNINSTALLED}/",
             {"slack_enabled": False, "email_enabled": True, "email_min_severity": "info"}),
            ("post", f"{BASE}/webhook-subscriptions/sync/", {}),
            ("post", f"{BASE}/reconciliation-runs/run/", {}),
            ("post", f"{BASE}/shop/test-connection/", {}),
            ("post", f"{BASE}/shop/disconnect/", {}),
        ]
        for method, url, body in writes:
            with self.subTest(url=url):
                response = getattr(self.client, method)(url, body, format="json")
                self.assertEqual(response.status_code, 403)


class ShopIsolationTests(ManagementAPITestCase):
    def test_lists_only_show_the_own_shop(self):
        mine = self.event()
        self.event(shop=self.other)
        my_note = self.notification()
        self.notification(shop=self.other)
        self.as_("owner")
        self.assertEqual(self.ids(self.client.get(f"{BASE}/webhook-events/")), [mine.pk])
        self.assertEqual(self.ids(self.client.get(f"{BASE}/notifications/")), [my_note.pk])

    def test_other_shops_objects_are_404(self):
        theirs = self.event(shop=self.other, status=E.DEAD)
        their_note = self.notification(shop=self.other)
        self.as_("owner")
        self.assertEqual(self.client.get(f"{BASE}/webhook-events/{theirs.pk}/").status_code, 404)
        response = self.client.post(f"{BASE}/webhook-events/{theirs.pk}/replay/")
        self.assertEqual(response.status_code, 404)
        response = self.client.post(f"{BASE}/notifications/{their_note.pk}/resend/")
        self.assertEqual(response.status_code, 404)

    def test_bulk_replay_ignores_other_shops_ids(self):
        theirs = self.event(shop=self.other, status=E.DEAD)
        self.as_("owner")
        response = self.client.post(
            f"{BASE}/webhook-events/replay/", {"ids": [theirs.pk]}, format="json"
        )
        self.assertEqual(response.data, {"replayed": [], "skipped": []})
        theirs.refresh_from_db()
        self.assertEqual(theirs.status, E.DEAD)


class WebhookEventTests(ManagementAPITestCase):
    def test_filters_by_status_topic_and_date(self):
        old = self.event(status=E.DEAD, topic="orders/create")
        ShopifyWebhookEvent.objects.filter(pk=old.pk).update(
            received_at=timezone.now() - timedelta(days=10)
        )
        new_dead = self.event(status=E.DEAD, topic="products/update")
        self.event(status=E.SUCCEEDED, topic="products/update")
        self.as_("staff")

        def ids(query):
            return self.ids(self.client.get(f"{BASE}/webhook-events/?{query}"))

        self.assertEqual(sorted(ids("status=dead")), sorted([old.pk, new_dead.pk]))
        self.assertEqual(ids("status=dead&topic=products/update"), [new_dead.pk])
        since = (timezone.now() - timedelta(days=1)).date().isoformat()
        self.assertEqual(ids(f"status=dead&received_after={since}"), [new_dead.pk])
        self.assertEqual(self.client.get(f"{BASE}/webhook-events/?status=nope").status_code, 400)
        response = self.client.get(f"{BASE}/webhook-events/?received_after=yesterday")
        self.assertEqual(response.status_code, 400)

    def test_stats_count_per_status_and_failure_rate(self):
        for status in (E.SUCCEEDED, E.SUCCEEDED, E.SUCCEEDED, E.DEAD, E.RETRY):
            self.event(status=status)
        self.event(shop=self.other, status=E.DEAD)
        self.as_("staff")
        data = self.client.get(f"{BASE}/webhook-events/stats/").data
        self.assertEqual(data["total"], 5)
        self.assertEqual(data["by_status"]["succeeded"], 3)
        self.assertEqual(data["by_status"]["pending"], 0)
        self.assertEqual(data["failure_rate"], 0.25)

    def test_dead_letter_view(self):
        dead = self.event(status=E.DEAD)
        self.event(status=E.RETRY)
        self.as_("staff")
        self.assertEqual(self.ids(self.client.get(f"{BASE}/webhook-events/dead/")), [dead.pk])

    def test_payload_only_for_owners_and_admins(self):
        event = self.event()
        self.as_("staff")
        self.assertIsNone(self.client.get(f"{BASE}/webhook-events/{event.pk}/").data["payload"])
        self.as_("admin")
        payload = self.client.get(f"{BASE}/webhook-events/{event.pk}/").data["payload"]
        self.assertEqual(payload, {"email": "kunde@example.com"})

    @patch("apps.shopify.services.webhook_dispatch.enqueue_event")
    def test_replay_one_dead_event_is_audited(self, enqueue):
        dead = self.event(status=E.DEAD, attempts=5)
        self.as_("admin")
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f"{BASE}/webhook-events/{dead.pk}/replay/")
        self.assertEqual(response.status_code, 200)
        dead.refresh_from_db()
        self.assertEqual((dead.status, dead.attempts), (E.PENDING, 0))
        entry = AuditLog.objects.get(action="webhook_event.replayed")
        self.assertEqual(entry.actor, self.users["admin"])
        enqueue.assert_called_once_with(dead.pk)

    def test_replay_of_a_non_dead_event_is_409(self):
        ok = self.event(status=E.SUCCEEDED)
        self.as_("owner")
        self.assertEqual(
            self.client.post(f"{BASE}/webhook-events/{ok.pk}/replay/").status_code, 409
        )

    @patch("apps.shopify.services.webhook_dispatch.enqueue_event")
    def test_bulk_replay_by_ids_and_by_topic(self, enqueue):
        a = self.event(status=E.DEAD, topic="orders/create")
        b = self.event(status=E.DEAD, topic="products/update")
        ok = self.event(status=E.SUCCEEDED)
        self.as_("owner")
        response = self.client.post(
            f"{BASE}/webhook-events/replay/", {"ids": [a.pk, ok.pk]}, format="json"
        )
        self.assertEqual(response.data, {"replayed": [a.pk], "skipped": [ok.pk]})

        response = self.client.post(
            f"{BASE}/webhook-events/replay/",
            {"all_dead": True, "topic": "products/update"}, format="json",
        )
        self.assertEqual(response.data["replayed"], [b.pk])

    def test_bulk_replay_needs_ids_or_all_dead(self):
        self.as_("owner")
        for body in ({}, {"ids": [1], "all_dead": True}):
            with self.subTest(body=body):
                response = self.client.post(f"{BASE}/webhook-events/replay/", body, format="json")
                self.assertEqual(response.status_code, 400)


class NotificationApiTests(ManagementAPITestCase):
    def test_filters(self):
        failed = self.notification(status=Notification.Status.FAILED)
        self.notification(status=Notification.Status.SENT)
        self.as_("staff")
        response = self.client.get(f"{BASE}/notifications/?status=failed&channel=slack")
        self.assertEqual(self.ids(response), [failed.pk])
        response = self.client.get(f"{BASE}/notifications/?severity=info")
        self.assertEqual(self.ids(response), [])

    @patch("apps.notifications.services.enqueue_send")
    def test_resend_failed_and_reject_sent(self, enqueue):
        failed = self.notification(status=Notification.Status.FAILED, attempts=5)
        sent = self.notification(status=Notification.Status.SENT)
        self.as_("admin")
        response = self.client.post(f"{BASE}/notifications/{failed.pk}/resend/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["status"], "pending")
        self.assertTrue(AuditLog.objects.filter(action="notification.resent").exists())
        self.assertEqual(
            self.client.post(f"{BASE}/notifications/{sent.pk}/resend/").status_code, 409
        )

    def test_routes_show_defaults_and_can_be_changed(self):
        self.as_("staff")
        routes = self.client.get(f"{BASE}/notification-routes/").data
        self.assertEqual(len(routes), len(EventType.values))
        self.assertTrue(all(route["is_default"] for route in routes))

        self.as_("owner")
        url = f"{BASE}/notification-routes/{EventType.STOCK_ALERT_OPENED}/"
        response = self.client.put(
            url,
            {"slack_enabled": False, "email_enabled": True, "email_min_severity": "critical"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data["is_default"])
        self.assertFalse(response.data["slack_enabled"])
        route = NotificationRoute.objects.get(shop=self.shop)
        self.assertEqual(route.email_min_severity, "critical")
        self.assertTrue(AuditLog.objects.filter(action="notification_routing.changed").exists())

    def test_unknown_route_and_bad_values(self):
        self.as_("owner")
        self.assertEqual(self.client.get(f"{BASE}/notification-routes/nope/").status_code, 404)
        response = self.client.put(
            f"{BASE}/notification-routes/{EventType.SHOP_UNINSTALLED}/",
            {"slack_enabled": True, "email_enabled": True, "email_min_severity": "loud"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)


class SubscriptionApiTests(ManagementAPITestCase):
    def test_health(self):
        WebhookSubscription.objects.create(
            shop=self.shop, topic="ORDERS_CREATE", callback_url="https://x", status="active"
        )
        WebhookSubscription.objects.create(
            shop=self.shop, topic="APP_UNINSTALLED", callback_url="https://x", status="error"
        )
        self.as_("staff")
        health = self.client.get(f"{BASE}/webhook-subscriptions/health/").data
        self.assertEqual((health["active"], health["error"]), (1, 1))
        self.assertFalse(health["healthy"])

    @patch("apps.shopify.services.webhook_subscriptions.sync_subscriptions")
    def test_sync_now(self, sync):
        sync.return_value = {"created": ["ORDERS_CREATE"], "updated": [], "deleted": [],
                             "unchanged": [], "errors": {}}
        self.as_("admin")
        response = self.client.post(f"{BASE}/webhook-subscriptions/sync/")
        self.assertEqual(response.status_code, 200)
        sync.assert_called_once_with(self.shop, actor=self.users["admin"])
        self.assertIn("health", response.data)


class AlertAndStockTests(ManagementAPITestCase):
    def setUp(self):
        super().setUp()
        product = Product.objects.create(
            shop=self.shop, shopify_product_id="gid://shopify/Product/1", name="Zelt", slug="zelt"
        )
        self.variant = ProductVariant.objects.create(
            shop=self.shop, product=product, shopify_variant_id="gid://shopify/ProductVariant/1",
            title="Default", sku="NL-ZELT", price="10", inventory_quantity=5,
        )

    def test_set_minimum_stock_opens_an_alert_listed_as_active(self):
        self.as_("owner")
        response = self.client.patch(
            f"{BASE}/variants/{self.variant.pk}/minimum-stock/", {"minimum_stock": 10},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        alerts = self.client.get(f"{BASE}/alerts/?status=active").data["results"]
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["variant_sku"], "NL-ZELT")
        self.assertEqual(alerts[0]["kind"], InventoryAlert.Kind.LOW_STOCK)
        self.assertEqual(self.client.get(f"{BASE}/alerts/?status=resolved").data["count"], 0)

    def test_minimum_stock_of_another_shop_is_404(self):
        self.as_("outsider")
        response = self.client.patch(
            f"{BASE}/variants/{self.variant.pk}/minimum-stock/", {"minimum_stock": 10},
            format="json",
        )
        self.assertEqual(response.status_code, 404)


class ReconciliationAndShopTests(ManagementAPITestCase):
    def test_history(self):
        ReconciliationRun.objects.create(
            shop=self.shop, trigger="scheduled", status="succeeded", started_at=timezone.now()
        )
        ReconciliationRun.objects.create(
            shop=self.other, trigger="scheduled", status="succeeded", started_at=timezone.now()
        )
        self.as_("staff")
        self.assertEqual(self.client.get(f"{BASE}/reconciliation-runs/").data["count"], 1)

    @patch("apps.shopify.tasks.reconcile_inventory_shop.delay")
    def test_run_now_queues_a_manual_run(self, delay):
        self.as_("admin")
        response = self.client.post(f"{BASE}/reconciliation-runs/run/")
        self.assertEqual(response.status_code, 202)
        delay.assert_called_once_with(
            self.shop.pk, trigger="manual", actor_id=self.users["admin"].pk
        )

    @patch("apps.shopify.tasks.reconcile_inventory_shop.delay")
    def test_run_now_refuses_while_running_or_disconnected(self, delay):
        ReconciliationRun.objects.create(
            shop=self.shop, trigger="scheduled", status="running", started_at=timezone.now()
        )
        self.as_("owner")
        self.assertEqual(self.client.post(f"{BASE}/reconciliation-runs/run/").status_code, 409)
        ReconciliationRun.objects.update(status="succeeded")
        Shop.objects.filter(pk=self.shop.pk).update(
            shopify_connection_status=Shop.ShopifyConnectionStatus.ERROR
        )
        self.assertEqual(self.client.post(f"{BASE}/reconciliation-runs/run/").status_code, 409)
        delay.assert_not_called()

    def test_shop_status(self):
        self.as_("staff")
        data = self.client.get(f"{BASE}/shop/").data
        self.assertEqual(data["domain"], "nordlicht.myshopify.com")
        self.assertEqual(data["connection_status"], "connected")
        self.assertFalse(data["has_access_token"])
        self.assertIn("healthy", data["subscriptions"])
        self.assertNotIn("shopify_access_token", data)

    def test_audit_log_filters_and_isolation(self):
        AuditLog.objects.create(shop=self.shop, action="shop.disconnected", entity_type="shop",
                                entity_id="1", actor_label="owner")
        AuditLog.objects.create(shop=self.other, action="shop.disconnected", entity_type="shop",
                                entity_id="2", actor_label="x")
        AuditLog.objects.create(shop=self.shop, action="catalog.sync", entity_type="shop",
                                entity_id="1", actor_label="owner")
        self.as_("owner")
        response = self.client.get(f"{BASE}/audit-log/?action=shop.disconnected")
        self.assertEqual(response.data["count"], 1)


class SchemaTests(ManagementAPITestCase):
    def test_schema_is_served(self):
        response = self.client.get("/api/schema/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"/api/manage/webhook-events/", response.content)

    def test_schema_is_valid_without_warnings(self):
        call_command("spectacular", "--validate", "--fail-on-warn", stdout=StringIO())


class CatalogSyncApiTests(ManagementAPITestCase):
    @patch("apps.shopify.tasks.sync_catalog_shop.delay")
    def test_admin_queues_a_catalog_sync(self, delay):
        self.as_("admin")
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f"{BASE}/shop/sync-catalog/")
        self.assertEqual(response.status_code, 202)
        delay.assert_called_once_with(self.shop.pk, actor_id=self.users["admin"].pk)

    @patch("apps.shopify.tasks.sync_catalog_shop.delay")
    def test_staff_cannot_and_disconnected_shop_refuses(self, delay):
        self.as_("staff")
        self.assertEqual(self.client.post(f"{BASE}/shop/sync-catalog/").status_code, 403)
        Shop.objects.filter(pk=self.shop.pk).update(
            shopify_connection_status=Shop.ShopifyConnectionStatus.ERROR
        )
        self.as_("owner")
        self.assertEqual(self.client.post(f"{BASE}/shop/sync-catalog/").status_code, 409)
        delay.assert_not_called()


class OrderSyncApiTests(ManagementAPITestCase):
    @patch("apps.shopify.tasks.sync_orders_shop.delay")
    def test_admin_queues_an_order_sync(self, delay):
        self.as_("admin")
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f"{BASE}/shop/sync-orders/")
        self.assertEqual(response.status_code, 202)
        delay.assert_called_once_with(self.shop.pk, actor_id=self.users["admin"].pk)

    @patch("apps.shopify.tasks.sync_orders_shop.delay")
    def test_staff_cannot_and_disconnected_shop_refuses(self, delay):
        self.as_("staff")
        self.assertEqual(self.client.post(f"{BASE}/shop/sync-orders/").status_code, 403)
        Shop.objects.filter(pk=self.shop.pk).update(
            shopify_connection_status=Shop.ShopifyConnectionStatus.ERROR
        )
        self.as_("owner")
        self.assertEqual(self.client.post(f"{BASE}/shop/sync-orders/").status_code, 409)
        delay.assert_not_called()
