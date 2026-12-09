"""Inventory reconciliation (V2-23)."""

from io import StringIO
from unittest.mock import patch

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from apps.audit.models import AuditLog
from apps.audit.services import Action
from apps.inventory.models import InventoryMovement, ReconciliationRun
from apps.inventory.services import record_stock_change
from apps.products.models import Product, ProductVariant
from apps.shopify.client import ShopifyRetryableError
from apps.shopify.services.reconciliation import (
    VARIANTS_QUERY,
    reconcile_all_shops,
    reconcile_inventory,
)
from apps.shops.models import Shop

Status = ReconciliationRun.Status


def node(variant_id, quantity, product_id=1):
    return {
        "id": f"gid://shopify/ProductVariant/{variant_id}",
        "inventoryQuantity": quantity,
        "product": {"id": f"gid://shopify/Product/{product_id}"},
    }


class FakeShopify:
    """Serves ``pages`` of variant nodes; a page can be an exception to raise."""

    def __init__(self, *pages, on_request=None):
        self.pages = list(pages)
        self.requests = []
        self.on_request = on_request

    def graphql(self, query, variables=None):
        assert query == VARIANTS_QUERY
        index = int(variables.get("after") or 0)
        self.requests.append(variables)
        if self.on_request:
            self.on_request(index)
        page = self.pages[index]
        if isinstance(page, Exception):
            raise page
        has_next = index + 1 < len(self.pages)
        return {
            "productVariants": {
                "nodes": page,
                "pageInfo": {
                    "hasNextPage": has_next,
                    "endCursor": str(index + 1) if has_next else None,
                },
            }
        }


class ReconciliationTestCase(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(
            name="Shop",
            domain="recon.myshopify.com",
            shopify_connection_status=Shop.ShopifyConnectionStatus.CONNECTED,
        )
        self.product = self.make_product(1)
        self.a = self.make_variant(self.product, 11, quantity=10)
        self.b = self.make_variant(self.product, 12, quantity=5)

    def make_product(self, n, shop=None):
        return Product.objects.create(
            shop=shop or self.shop,
            shopify_product_id=f"gid://shopify/Product/{n}",
            name=f"Product {n}",
            slug=f"product-{n}",
        )

    def make_variant(self, product, n, quantity):
        return ProductVariant.objects.create(
            shop=product.shop,
            product=product,
            shopify_variant_id=f"gid://shopify/ProductVariant/{n}",
            title=f"Variant {n}",
            price="10",
            inventory_quantity=quantity,
        )

    def reconcile(self, client, **kwargs):
        return reconcile_inventory(self.shop, client=client, **kwargs)

    def quantity(self, variant):
        variant.refresh_from_db()
        return variant.inventory_quantity


class ReconcileTests(ReconciliationTestCase):
    def test_no_differences(self):
        run = self.reconcile(FakeShopify([node(11, 10), node(12, 5)]))

        self.assertEqual(run.status, Status.SUCCEEDED)
        self.assertEqual(run.variants_checked, 2)
        self.assertEqual(run.variants_fixed, 0)
        self.assertFalse(InventoryMovement.objects.exists())
        self.assertIsNotNone(run.finished_at)
        self.assertIsNotNone(run.duration_ms)
        self.assertEqual(run.attention_reason, "")

    def test_quantity_drift_is_fixed_through_the_stock_history(self):
        run = self.reconcile(FakeShopify([node(11, 7), node(12, 5)]))

        self.assertEqual(run.variants_fixed, 1)
        self.assertEqual(self.quantity(self.a), 7)
        movement = InventoryMovement.objects.get()
        self.assertEqual(movement.source, InventoryMovement.Source.RECONCILIATION)
        self.assertEqual((movement.previous_quantity, movement.new_quantity), (10, 7))

    def test_pages_are_followed(self):
        client = FakeShopify([node(11, 1)], [node(12, 2)])

        run = self.reconcile(client)

        self.assertEqual(len(client.requests), 2)
        self.assertEqual(run.variants_fixed, 2)

    def test_variant_missing_in_shopify_is_soft_deleted(self):
        run = self.reconcile(FakeShopify([node(11, 10)]))

        self.assertEqual(run.variants_soft_deleted, 1)
        self.b.refresh_from_db()
        self.assertTrue(self.b.is_deleted)
        self.assertIsNotNone(self.b.deleted_at)
        self.a.refresh_from_db()
        self.assertFalse(self.a.is_deleted)

    def test_product_missing_in_shopify_is_soft_deleted(self):
        other = self.make_product(2)
        gone = self.make_variant(other, 21, quantity=3)

        run = self.reconcile(FakeShopify([node(11, 10), node(12, 5)]))

        self.assertEqual(run.products_soft_deleted, 1)
        self.assertEqual(run.variants_soft_deleted, 1)
        other.refresh_from_db()
        gone.refresh_from_db()
        self.assertTrue(other.is_deleted)
        self.assertTrue(gone.is_deleted)
        self.product.refresh_from_db()
        self.assertFalse(self.product.is_deleted)

    def test_variant_unknown_locally_is_counted_not_created(self):
        run = self.reconcile(FakeShopify([node(11, 10), node(12, 5), node(99, 4, product_id=9)]))

        self.assertEqual(run.variants_unknown, 1)
        self.assertFalse(ProductVariant.objects.filter(shopify_variant_id__endswith="/99").exists())

    def test_untracked_quantity_is_left_alone(self):
        run = self.reconcile(FakeShopify([node(11, None), node(12, 5)]))

        self.assertEqual(run.variants_fixed, 0)
        self.assertEqual(self.quantity(self.a), 10)

    def test_other_shops_are_not_touched(self):
        other_shop = Shop.objects.create(name="Other", domain="other-recon.myshopify.com")
        foreign = self.make_variant(self.make_product(5, shop=other_shop), 11, quantity=1)

        self.reconcile(FakeShopify([node(11, 99), node(12, 5)]))

        self.assertEqual(self.quantity(foreign), 1)
        foreign.refresh_from_db()
        self.assertFalse(foreign.is_deleted)

    def test_change_during_the_run_wins(self):
        def webhook_arrives(index):
            # A webhook applies a newer value while the run reads this page.
            record_stock_change(self.a, 3, source=InventoryMovement.Source.WEBHOOK)

        run = self.reconcile(FakeShopify([node(11, 7), node(12, 5)], on_request=webhook_arrives))

        self.assertEqual(run.variants_skipped_recent, 1)
        self.assertEqual(run.variants_fixed, 0)
        self.assertEqual(self.quantity(self.a), 3)

    def test_empty_listing_deletes_nothing(self):
        run = self.reconcile(FakeShopify([]))

        self.assertEqual(run.status, Status.SUCCEEDED)
        self.assertEqual(run.variants_soft_deleted, 0)
        self.assertEqual(ProductVariant.objects.alive().count(), 2)


class FailureTests(ReconciliationTestCase):
    def test_api_failure_halfway_keeps_fixes_and_deletes_nothing(self):
        client = FakeShopify(
            [node(11, 7)], ShopifyRetryableError("Shopify GraphQL request failed: HTTP 503")
        )

        run = self.reconcile(client)

        self.assertEqual(run.status, Status.FAILED)
        self.assertIn("503", run.error)
        self.assertEqual(run.variants_fixed, 1)
        self.assertEqual(self.quantity(self.a), 7)
        self.b.refresh_from_db()
        self.assertFalse(self.b.is_deleted)
        self.assertIsNotNone(run.finished_at)

    def test_error_text_is_redacted(self):
        run = self.reconcile(FakeShopify(ShopifyRetryableError("token shpat_secret123 refused")))

        self.assertNotIn("shpat_secret123", run.error)

    def test_one_failing_fix_does_not_stop_the_run(self):
        real = record_stock_change

        def flaky(variant, quantity, **kwargs):
            if variant.pk == self.a.pk:
                raise RuntimeError("database hiccup")
            return real(variant, quantity, **kwargs)

        with patch("apps.shopify.services.reconciliation.record_stock_change", side_effect=flaky):
            run = self.reconcile(FakeShopify([node(11, 1), node(12, 2)]))

        self.assertEqual(run.status, Status.SUCCEEDED)
        self.assertEqual(run.variants_failed, 1)
        self.assertEqual(run.variants_fixed, 1)
        self.assertEqual(self.quantity(self.b), 2)

    def test_unexpected_error_marks_the_run_failed_and_raises(self):
        with patch(
            "apps.shopify.services.reconciliation._soft_delete_missing",
            side_effect=RuntimeError("bug"),
        ):
            with self.assertRaises(RuntimeError):
                self.reconcile(FakeShopify([node(11, 10), node(12, 5)]))

        run = ReconciliationRun.objects.get()
        self.assertEqual(run.status, Status.FAILED)
        self.assertIn("RuntimeError", run.error)


class AttentionTests(ReconciliationTestCase):
    @override_settings(RECONCILIATION_ALERT_FAILURE_STREAK=3)
    def test_repeated_failures_need_attention(self):
        broken = ShopifyRetryableError("down")

        first = self.reconcile(FakeShopify(broken))
        second = self.reconcile(FakeShopify(broken))
        third = self.reconcile(FakeShopify(broken))

        self.assertEqual(first.attention_reason, "")
        self.assertEqual(second.attention_reason, "")
        self.assertIn("3 times in a row", third.attention_reason)
        self.assertIsNone(third.notified_at)

    @override_settings(RECONCILIATION_ALERT_FAILURE_STREAK=2)
    def test_a_success_breaks_the_streak(self):
        self.reconcile(FakeShopify(ShopifyRetryableError("down")))
        self.reconcile(FakeShopify([node(11, 10), node(12, 5)]))

        run = self.reconcile(FakeShopify(ShopifyRetryableError("down")))

        self.assertEqual(run.attention_reason, "")

    @override_settings(RECONCILIATION_ALERT_FIX_THRESHOLD=2)
    def test_many_fixes_need_attention(self):
        run = self.reconcile(FakeShopify([node(11, 1), node(12, 2)]))

        self.assertIn("fixed 2 variants", run.attention_reason)


class TriggerTests(ReconciliationTestCase):
    def test_scheduled_runs_are_not_audited(self):
        self.reconcile(FakeShopify([node(11, 10), node(12, 5)]))

        self.assertFalse(AuditLog.objects.exists())

    def test_manual_run_is_audited(self):
        run = self.reconcile(
            FakeShopify([node(11, 9), node(12, 5)]), trigger=ReconciliationRun.Trigger.MANUAL
        )

        entry = AuditLog.objects.get(action=Action.RECONCILIATION_RUN)
        self.assertEqual(entry.entity_id, str(run.pk))
        self.assertEqual(entry.after["fixed"], 1)
        self.assertEqual(entry.actor_label, "system")

    @patch("apps.shopify.services.reconciliation.ShopifyClient")
    def test_command_runs_one_shop(self, client_class):
        client_class.return_value = FakeShopify([node(11, 4), node(12, 5)])
        out = StringIO()

        call_command("reconcile_inventory", "--shop-id", str(self.shop.pk), stdout=out)

        self.assertIn("fixed 1", out.getvalue())
        run = ReconciliationRun.objects.get()
        self.assertEqual(run.trigger, ReconciliationRun.Trigger.MANUAL)

    @patch("apps.shopify.services.reconciliation.ShopifyClient")
    def test_command_fails_when_a_run_fails(self, client_class):
        client_class.return_value = FakeShopify(ShopifyRetryableError("down"))

        with self.assertRaises(CommandError):
            call_command("reconcile_inventory", "--all", stdout=StringIO(), stderr=StringIO())

    def test_command_unknown_shop(self):
        with self.assertRaises(CommandError):
            call_command("reconcile_inventory", "--shop-id", "999", stdout=StringIO())

    @patch("apps.shopify.services.reconciliation.ShopifyClient")
    def test_nightly_job_covers_active_connected_shops(self, client_class):
        Shop.objects.create(name="Never connected", domain="new-recon.myshopify.com")
        Shop.objects.create(
            name="Inactive", domain="old-recon.myshopify.com", is_active=False,
            shopify_connection_status=Shop.ShopifyConnectionStatus.CONNECTED,
        )
        client_class.return_value = FakeShopify([node(11, 10), node(12, 5)])

        runs = reconcile_all_shops()

        self.assertEqual([run.shop for run in runs], [self.shop])
