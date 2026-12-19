"""Low-stock alert lifecycle (V2-09)."""

from io import StringIO

from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from apps.inventory.alerts import (
    alert_kind,
    evaluate_stock_alerts,
    mark_alert_notified,
    pending_open_notifications,
    pending_resolution_notifications,
)
from apps.inventory.models import InventoryAlert, InventoryMovement
from apps.inventory.services import record_stock_change
from apps.products.models import Product, ProductVariant
from apps.products.services.product_service import update_variant_minimum_stock
from apps.shopify.services.product_deletion import soft_delete_product
from apps.shops.models import Shop

Kind = InventoryAlert.Kind
Status = InventoryAlert.Status
Source = InventoryMovement.Source


class AlertTestCase(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="alerts.myshopify.com")
        self.product = Product.objects.create(
            shop=self.shop, shopify_product_id="gid://shopify/Product/1", name="Zelt", slug="zelt"
        )
        self.variant = ProductVariant.objects.create(
            shop=self.shop,
            product=self.product,
            shopify_variant_id="gid://shopify/ProductVariant/1",
            title="Default",
            price="10",
            inventory_quantity=20,
            minimum_stock=10,
        )

    def stock(self, quantity, source=Source.WEBHOOK):
        return record_stock_change(self.variant, quantity, source=source)

    def active(self):
        return list(InventoryAlert.objects.filter(variant=self.variant, status=Status.ACTIVE))

    def only_active(self):
        active = self.active()
        self.assertEqual(len(active), 1, f"expected one active alert, got {active}")
        return active[0]


class RuleTests(TestCase):
    def test_alert_kind(self):
        cases = [
            (5, None, None),
            (0, None, None),
            (0, 10, Kind.OUT_OF_STOCK),
            (-2, 10, Kind.OVERSOLD),
            (-2, None, Kind.OVERSOLD),
            (9, 10, Kind.LOW_STOCK),
            (10, 10, None),
            (11, 10, None),
            (0, 0, Kind.OUT_OF_STOCK),
            (1, 0, None),
        ]
        for quantity, minimum, expected in cases:
            with self.subTest(quantity=quantity, minimum=minimum):
                self.assertEqual(alert_kind(quantity, minimum), expected)

    def test_untracked_variants_never_alert(self):
        for quantity, minimum in [(-5, 10), (0, 10), (3, 10), (-1, None)]:
            with self.subTest(quantity=quantity, minimum=minimum):
                self.assertIsNone(alert_kind(quantity, minimum, tracked=False))


class OversoldTests(AlertTestCase):
    def test_oversold_alerts_even_without_a_minimum(self):
        self.variant.minimum_stock = None
        self.variant.save(update_fields=["minimum_stock"])

        self.stock(-3)

        alert = self.only_active()
        self.assertEqual(alert.kind, Kind.OVERSOLD)
        self.assertEqual(alert.threshold, 0)
        self.assertEqual(alert.quantity_at_trigger, -3)

    def test_out_of_stock_turns_into_oversold_and_back(self):
        self.stock(0)
        self.assertEqual(self.only_active().kind, Kind.OUT_OF_STOCK)

        self.stock(-2)
        self.assertEqual(self.only_active().kind, Kind.OVERSOLD)

        self.stock(0)
        self.assertEqual(self.only_active().kind, Kind.OUT_OF_STOCK)

        self.stock(25)
        self.assertEqual(self.active(), [])

    def test_untracked_variant_gets_no_alert(self):
        self.variant.inventory_tracked = False
        self.variant.save(update_fields=["inventory_tracked"])

        self.stock(-4)

        self.assertEqual(self.active(), [])

    def test_refresh_opens_oversold_for_variants_without_minimum(self):
        ProductVariant.objects.filter(pk=self.variant.pk).update(
            minimum_stock=None, inventory_quantity=-1
        )

        call_command("refresh_stock_alerts", "--shop-id", str(self.shop.pk), stdout=StringIO())

        self.assertEqual(self.only_active().kind, Kind.OVERSOLD)


class LifecycleTests(AlertTestCase):
    def test_dropping_below_the_minimum_opens_an_alert(self):
        self.stock(4)

        alert = self.only_active()
        self.assertEqual(alert.kind, Kind.LOW_STOCK)
        self.assertEqual(alert.threshold, 10)
        self.assertEqual(alert.quantity_at_trigger, 4)
        self.assertEqual(alert.shop, self.shop)
        self.assertIsNotNone(alert.triggered_at)
        self.assertIsNone(alert.notified_at)

    def test_staying_low_opens_no_duplicate(self):
        self.stock(8)
        self.stock(5)
        self.stock(2)

        self.assertEqual(InventoryAlert.objects.count(), 1)
        self.assertEqual(self.only_active().quantity_at_trigger, 8)

    def test_recovering_resolves_it(self):
        self.stock(4)

        self.stock(10)

        self.assertEqual(self.active(), [])
        alert = InventoryAlert.objects.get()
        self.assertEqual(alert.status, Status.RESOLVED)
        self.assertEqual(alert.quantity_at_resolution, 10)
        self.assertIsNotNone(alert.resolved_at)

    def test_low_to_out_of_stock_and_back(self):
        self.stock(4)
        self.stock(0)

        out = self.only_active()
        self.assertEqual(out.kind, Kind.OUT_OF_STOCK)
        low = InventoryAlert.objects.get(kind=Kind.LOW_STOCK)
        self.assertEqual(low.status, Status.RESOLVED)
        self.assertEqual(low.quantity_at_resolution, 0)

        self.stock(3)

        self.assertEqual(self.only_active().kind, Kind.LOW_STOCK)
        out.refresh_from_db()
        self.assertEqual(out.status, Status.RESOLVED)
        self.assertEqual(InventoryAlert.objects.count(), 3)

    def test_straight_to_out_of_stock(self):
        self.stock(0)

        self.assertEqual(self.only_active().kind, Kind.OUT_OF_STOCK)

    def test_a_new_low_period_opens_a_new_alert(self):
        self.stock(4)
        self.stock(15)
        self.stock(3)

        self.assertEqual(InventoryAlert.objects.count(), 2)
        self.assertEqual(self.only_active().quantity_at_trigger, 3)

    def test_unchanged_quantity_does_nothing(self):
        self.stock(20)

        self.assertFalse(InventoryAlert.objects.exists())

    def test_every_stock_source_is_checked(self):
        self.stock(4, source=Source.RECONCILIATION)

        self.assertEqual(self.only_active().kind, Kind.LOW_STOCK)


class MissingThresholdTests(AlertTestCase):
    def setUp(self):
        super().setUp()
        self.variant.minimum_stock = None
        self.variant.save()

    def test_no_minimum_means_no_alerts(self):
        self.stock(3)
        self.stock(0)

        self.assertFalse(InventoryAlert.objects.exists())


class ThresholdChangeTests(AlertTestCase):
    def test_raising_the_minimum_above_stock_opens_an_alert(self):
        update_variant_minimum_stock(self.variant.pk, 25)

        alert = self.only_active()
        self.assertEqual(alert.kind, Kind.LOW_STOCK)
        self.assertEqual(alert.threshold, 25)
        self.assertEqual(alert.quantity_at_trigger, 20)

    def test_lowering_the_minimum_below_stock_resolves_it(self):
        self.stock(8)

        update_variant_minimum_stock(self.variant.pk, 5)

        self.assertEqual(self.active(), [])

    def test_removing_the_minimum_resolves_it(self):
        self.stock(8)

        update_variant_minimum_stock(self.variant.pk, None)

        self.assertEqual(self.active(), [])
        self.assertEqual(InventoryAlert.objects.get().status, Status.RESOLVED)

    def test_changing_the_minimum_while_still_low_keeps_the_alert(self):
        self.stock(8)
        alert = self.only_active()

        update_variant_minimum_stock(self.variant.pk, 12)

        self.assertEqual(self.only_active().pk, alert.pk)
        self.assertEqual(self.only_active().threshold, 10)

    def test_setting_a_minimum_on_an_empty_variant_opens_out_of_stock(self):
        self.variant.minimum_stock = None
        self.variant.save()
        self.stock(0)
        self.assertFalse(InventoryAlert.objects.exists())

        update_variant_minimum_stock(self.variant.pk, 3)

        self.assertEqual(self.only_active().kind, Kind.OUT_OF_STOCK)


class ConsistencyTests(AlertTestCase):
    def test_a_rolled_back_change_leaves_no_alert(self):
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                self.stock(4)
                raise RuntimeError("handler failed after the stock change")

        self.assertFalse(InventoryAlert.objects.exists())

    def test_retrying_the_same_change_opens_one_alert(self):
        # First attempt rolls back (webhook retry), the second commits.
        with self.assertRaises(RuntimeError):
            with transaction.atomic():
                self.stock(4)
                raise RuntimeError("Shopify timeout later in the handler")
        self.variant.refresh_from_db()

        self.stock(4)

        self.assertEqual(InventoryAlert.objects.count(), 1)

    def test_only_one_active_alert_per_variant_and_kind(self):
        self.stock(4)

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                InventoryAlert.objects.create(
                    shop=self.shop, variant=self.variant, kind=Kind.LOW_STOCK,
                    threshold=10, quantity_at_trigger=4, triggered_at=timezone.now(),
                )

    def test_evaluating_twice_changes_nothing(self):
        self.stock(4)

        result = evaluate_stock_alerts(self.variant)

        self.assertEqual(result, {"opened": [], "resolved": []})

    def test_deleting_the_product_resolves_its_alerts(self):
        self.stock(4)

        soft_delete_product(self.shop, self.product.shopify_product_id)

        self.assertEqual(self.active(), [])


class OutboxTests(AlertTestCase):
    def test_opened_and_resolved_messages_are_recorded_once(self):
        self.stock(4)
        alert = self.only_active()
        self.assertEqual(list(pending_open_notifications(self.shop)), [alert])

        self.assertTrue(mark_alert_notified(alert))
        self.assertFalse(mark_alert_notified(alert))
        self.assertEqual(list(pending_open_notifications()), [])
        self.assertEqual(list(pending_resolution_notifications()), [])

        self.stock(12)

        self.assertEqual(list(pending_resolution_notifications(self.shop)), [alert])
        self.assertTrue(mark_alert_notified(alert, resolution=True))
        self.assertFalse(mark_alert_notified(alert, resolution=True))
        self.assertEqual(list(pending_resolution_notifications()), [])


class RefreshCommandTests(AlertTestCase):
    def test_backfills_variants_that_were_already_low(self):
        ProductVariant.objects.filter(pk=self.variant.pk).update(inventory_quantity=3)
        out = StringIO()

        call_command("refresh_stock_alerts", "--shop-id", str(self.shop.pk), stdout=out)
        call_command("refresh_stock_alerts", "--all", stdout=out)

        self.assertEqual(self.only_active().quantity_at_trigger, 3)
        self.assertIn("opened 1", out.getvalue())
        self.assertIn("opened 0", out.getvalue())
