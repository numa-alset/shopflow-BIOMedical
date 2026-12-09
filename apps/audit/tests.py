"""Audit trail (V2-20)."""

from io import StringIO
from unittest.mock import Mock, patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from apps.audit import services as audit
from apps.audit.context import bind_audit_context
from apps.audit.models import AuditLog
from apps.products.models import Product, ProductVariant
from apps.products.services.product_service import update_variant_minimum_stock
from apps.shopify.client import ShopifyAPIError
from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shopify.services import webhook_events
from apps.shopify.services.product_sync import run_manual_sync
from apps.shops.models import Shop, ShopMembership
from apps.shops.services import (
    check_shop_connection,
    disconnect_shop,
    remove_membership,
    save_membership,
)

Action = audit.Action
User = get_user_model()


class AuditFixtureMixin:
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="audit.myshopify.com")
        self.user = User.objects.create_user(username="owner", password="test-password")

    def only_entry(self, action):
        entries = AuditLog.objects.filter(action=action)
        self.assertEqual(entries.count(), 1, f"expected one {action} entry")
        return entries.get()


class RecordTests(AuditFixtureMixin, TestCase):
    def test_records_actor_entity_and_values(self):
        entry = audit.record(
            "test.action", actor=self.user, shop=self.shop, entity=self.shop,
            before={"a": 1}, after={"a": 2},
        )

        self.assertEqual(entry.actor, self.user)
        self.assertEqual(entry.actor_label, "owner")
        self.assertEqual(entry.entity_type, "shops.shop")
        self.assertEqual(entry.entity_id, str(self.shop.pk))
        self.assertEqual(entry.before, {"a": 1})
        self.assertEqual(entry.after, {"a": 2})
        self.assertFalse(entry.is_system)

    def test_no_actor_is_system(self):
        entry = audit.record("test.action", entity_type="job")

        self.assertIsNone(entry.actor)
        self.assertEqual(entry.actor_label, "system")
        self.assertTrue(entry.is_system)

    def test_ip_and_request_id_come_from_the_request_context(self):
        with bind_audit_context(ip="203.0.113.7", request_id="req-1"):
            entry = audit.record("test.action", entity_type="job")

        self.assertEqual(entry.ip, "203.0.113.7")
        self.assertEqual(entry.request_id, "req-1")

    def test_entity_is_required(self):
        with self.assertRaises(ValueError):
            audit.record("test.action")

    def test_secrets_are_masked(self):
        entry = audit.record(
            "test.action",
            entity_type="job",
            before={
                "shopify_access_token": "shpat_abc123",
                "nested": {"client_secret": "s3cret", "password": "pw", "api_key": "k"},
                "note": "used token shpat_zzz999 for customer anna@example.com",
            },
            after={"items": [{"Authorization": "Bearer abc.def"}], "ok": True},
        )

        self.assertEqual(entry.before["shopify_access_token"], "[redacted]")
        self.assertEqual(
            entry.before["nested"],
            {"client_secret": "[redacted]", "password": "[redacted]", "api_key": "[redacted]"},
        )
        self.assertNotIn("shpat_zzz999", entry.before["note"])
        self.assertNotIn("anna@example.com", entry.before["note"])
        self.assertEqual(entry.after["items"][0]["Authorization"], "[redacted]")
        self.assertIs(entry.after["ok"], True)

    def test_entries_are_append_only(self):
        entry = audit.record("test.action", entity_type="job")

        entry.action = "changed"
        with self.assertRaises(ValueError):
            entry.save()
        with self.assertRaises(ValueError):
            entry.delete()

    def test_changes_keeps_only_changed_keys(self):
        self.assertEqual(
            audit.changes({"a": 1, "b": 2}, {"a": 1, "b": 3}),
            ({"b": 2}, {"b": 3}),
        )


class AdminIsReadOnlyTests(TestCase):
    def test_no_add_change_or_delete(self):
        model_admin = admin.site._registry[AuditLog]
        request = RequestFactory().get("/")
        request.user = User.objects.create_superuser("root", password="x")

        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))


class ShopConnectionAuditTests(AuditFixtureMixin, TestCase):
    def test_successful_connection_test(self):
        client = Mock()
        client.test_connection.return_value = {"name": "Shop"}

        check_shop_connection(self.shop, client=client, actor=self.user)

        entry = self.only_entry(Action.SHOP_CONNECTION_TESTED)
        self.assertEqual(entry.actor, self.user)
        self.assertEqual(entry.before["connection_status"], "disconnected")
        self.assertEqual(entry.after["connection_status"], "connected")
        self.assertIs(entry.after["succeeded"], True)

    def test_failed_connection_test_is_audited_too(self):
        client = Mock()
        client.test_connection.side_effect = ShopifyAPIError("boom")

        with self.assertRaises(ShopifyAPIError):
            check_shop_connection(self.shop, client=client, actor=self.user)

        entry = self.only_entry(Action.SHOP_CONNECTION_TESTED)
        self.assertEqual(entry.after["connection_status"], "error")
        self.assertIs(entry.after["succeeded"], False)

    def test_disconnect_never_stores_the_token(self):
        self.shop.shopify_access_token = "shpat_secret_value"
        self.shop.shopify_connection_status = Shop.ShopifyConnectionStatus.CONNECTED
        self.shop.save()

        disconnect_shop(self.shop, actor=self.user)

        entry = self.only_entry(Action.SHOP_DISCONNECTED)
        self.assertEqual(entry.before, {"connection_status": "connected", "has_token": True})
        self.assertEqual(entry.after, {"connection_status": "disconnected", "has_token": False})
        self.assertNotIn("shpat_secret_value", str(entry.before) + str(entry.after))


class ShopEndpointAuditTests(AuditFixtureMixin, APITestCase):
    def setUp(self):
        super().setUp()
        ShopMembership.objects.create(user=self.user, shop=self.shop, role="owner")
        self.client.force_authenticate(self.user)

    def test_disconnect_endpoint_records_user_ip_and_request_id(self):
        response = self.client.post(
            reverse("shopify-disconnect"), HTTP_X_REQUEST_ID="req-abc", REMOTE_ADDR="198.51.100.4"
        )

        self.assertEqual(response.status_code, 200)
        entry = self.only_entry(Action.SHOP_DISCONNECTED)
        self.assertEqual(entry.actor, self.user)
        self.assertEqual(entry.ip, "198.51.100.4")
        self.assertEqual(entry.request_id, "req-abc")

    @override_settings(REST_FRAMEWORK={"NUM_PROXIES": 0})
    def test_forwarded_for_is_ignored_without_trusted_proxies(self):
        self.client.post(
            reverse("shopify-disconnect"),
            REMOTE_ADDR="198.51.100.4",
            HTTP_X_FORWARDED_FOR="10.9.9.9",
        )

        self.assertEqual(self.only_entry(Action.SHOP_DISCONNECTED).ip, "198.51.100.4")


class MembershipAuditTests(AuditFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.member = User.objects.create_user(username="member", password="test-password")

    def test_added(self):
        membership = save_membership(
            ShopMembership(user=self.member, shop=self.shop, role="staff"), actor=self.user
        )

        entry = self.only_entry(Action.MEMBERSHIP_ADDED)
        self.assertEqual(entry.actor, self.user)
        self.assertEqual(entry.entity_id, str(membership.pk))
        self.assertIsNone(entry.before)
        self.assertEqual(entry.after["role"], "staff")
        self.assertEqual(entry.after["username"], "member")

    def test_role_change_records_only_the_diff(self):
        membership = ShopMembership.objects.create(user=self.member, shop=self.shop, role="staff")

        membership.role = "admin"
        save_membership(membership, actor=self.user)

        entry = self.only_entry(Action.MEMBERSHIP_ROLE_CHANGED)
        self.assertEqual(entry.before, {"role": "staff"})
        self.assertEqual(entry.after, {"role": "admin"})

    def test_saving_without_changes_writes_nothing(self):
        membership = ShopMembership.objects.create(user=self.member, shop=self.shop, role="staff")

        save_membership(membership, actor=self.user)

        self.assertFalse(AuditLog.objects.exists())

    def test_removed(self):
        membership = ShopMembership.objects.create(user=self.member, shop=self.shop, role="staff")
        pk = membership.pk

        remove_membership(membership, actor=self.user)

        entry = self.only_entry(Action.MEMBERSHIP_REMOVED)
        self.assertEqual(entry.entity_id, str(pk))
        self.assertEqual(entry.before["role"], "staff")
        self.assertIsNone(entry.after)
        self.assertFalse(ShopMembership.objects.filter(pk=pk).exists())

    def test_admin_changes_go_through_the_service(self):
        model_admin = admin.site._registry[ShopMembership]
        request = RequestFactory().post("/")
        request.user = self.user
        membership = ShopMembership(user=self.member, shop=self.shop, role="staff")

        model_admin.save_model(request, membership, form=None, change=False)
        model_admin.delete_model(request, membership)

        actions = list(AuditLog.objects.order_by("pk").values_list("action", "actor_label"))
        self.assertEqual(
            actions, [(Action.MEMBERSHIP_ADDED, "owner"), (Action.MEMBERSHIP_REMOVED, "owner")]
        )


class MinimumStockAuditTests(AuditFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        product = Product.objects.create(
            shop=self.shop, shopify_product_id="gid://shopify/Product/1", name="P", slug="p"
        )
        self.variant = ProductVariant.objects.create(
            shop=self.shop, product=product, shopify_variant_id="gid://shopify/ProductVariant/1",
            title="Default", price="10", inventory_quantity=4, minimum_stock=5,
        )

    def test_change_is_audited(self):
        update_variant_minimum_stock(self.variant.pk, 10, actor=self.user)

        entry = self.only_entry(Action.MINIMUM_STOCK_CHANGED)
        self.assertEqual(entry.actor, self.user)
        self.assertEqual(entry.entity_type, "products.productvariant")
        self.assertEqual(entry.before, {"minimum_stock": 5})
        self.assertEqual(entry.after, {"minimum_stock": 10})

    def test_same_value_is_not_audited(self):
        update_variant_minimum_stock(self.variant.pk, 5, actor=self.user)

        self.assertFalse(AuditLog.objects.exists())

    def test_api_endpoint_records_the_user(self):
        ShopMembership.objects.create(user=self.user, shop=self.shop, role="owner")
        from rest_framework.test import APIClient

        client = APIClient()
        client.force_authenticate(self.user)
        response = client.patch(
            f"/api/products/variants/{self.variant.pk}/minimum-stock/",
            {"minimum_stock": None},
            format="json",
        )

        self.assertEqual(response.status_code, 200)
        entry = self.only_entry(Action.MINIMUM_STOCK_CHANGED)
        self.assertEqual(entry.actor, self.user)
        self.assertEqual(entry.after, {"minimum_stock": None})

    def test_admin_list_edit_is_audited(self):
        model_admin = admin.site._registry[ProductVariant]
        request = RequestFactory().post("/")
        request.user = self.user
        self.variant.minimum_stock = 2

        model_admin.save_model(request, self.variant, form=None, change=True)

        self.variant.refresh_from_db()
        self.assertEqual(self.variant.minimum_stock, 2)
        self.assertEqual(self.only_entry(Action.MINIMUM_STOCK_CHANGED).after, {"minimum_stock": 2})


class ManualSyncAuditTests(AuditFixtureMixin, TestCase):
    @patch("apps.shopify.services.product_sync.sync_products")
    def test_success(self, sync):
        sync.return_value = {"success": True, "products_created": 2}

        run_manual_sync(self.shop)

        entry = self.only_entry(Action.CATALOG_SYNC)
        self.assertEqual(entry.actor_label, "system")
        self.assertEqual(entry.after, {"succeeded": True, "success": True, "products_created": 2})

    @patch("apps.shopify.services.product_sync.sync_products")
    def test_failure_is_audited_and_raised(self, sync):
        sync.side_effect = ShopifyAPIError("HTTP 500 for token shpat_leak")

        with self.assertRaises(ShopifyAPIError):
            run_manual_sync(self.shop, actor=self.user)

        entry = self.only_entry(Action.CATALOG_SYNC)
        self.assertIs(entry.after["succeeded"], False)
        self.assertNotIn("shpat_leak", entry.after["error"])

    @patch("apps.shopify.services.product_sync.sync_products")
    def test_command_is_audited(self, sync):
        sync.return_value = {
            "success": True, "products_created": 0, "products_updated": 1,
            "variants_created": 0, "variants_updated": 1,
        }

        call_command("sync_shopify_products", "--shop-id", str(self.shop.pk), stdout=StringIO())

        self.assertEqual(self.only_entry(Action.CATALOG_SYNC).actor_label, "system")


class ReplayAuditTests(AuditFixtureMixin, TestCase):
    def dead_event(self, webhook_id="w-1"):
        return ShopifyWebhookEvent.objects.create(
            shop=self.shop, webhook_id=webhook_id, topic="orders/create",
            shop_domain=self.shop.domain, payload={}, status=WebhookEventStatus.DEAD, attempts=5,
        )

    def test_replay_is_audited(self):
        event = self.dead_event()

        webhook_events.requeue(event, actor=self.user)

        entry = self.only_entry(Action.WEBHOOK_EVENT_REPLAYED)
        self.assertEqual(entry.actor, self.user)
        self.assertEqual(entry.shop, self.shop)
        self.assertEqual(entry.before, {"status": "dead", "attempts": 5})
        self.assertEqual(entry.after["status"], "pending")

    def test_invalid_replay_writes_nothing(self):
        event = self.dead_event()
        event.status = WebhookEventStatus.SUCCEEDED
        event.save()

        with self.assertRaises(webhook_events.InvalidTransition):
            webhook_events.requeue(event, actor=self.user)
        self.assertFalse(AuditLog.objects.exists())

    def test_command_replay_is_system(self):
        self.dead_event()

        call_command("replay_webhook_events", "--all-dead", stdout=StringIO())

        self.assertEqual(self.only_entry(Action.WEBHOOK_EVENT_REPLAYED).actor_label, "system")

    def test_admin_replay_records_the_user(self):
        self.dead_event()
        model_admin = admin.site._registry[ShopifyWebhookEvent]
        request = RequestFactory().post("/")
        request.user = self.user
        model_admin.message_user = Mock()

        model_admin.replay_dead_events(request, ShopifyWebhookEvent.objects.all())

        self.assertEqual(self.only_entry(Action.WEBHOOK_EVENT_REPLAYED).actor, self.user)
