"""Inventory movement history (V2-10)."""

from unittest.mock import patch

from django.contrib import admin
from django.test import RequestFactory, TestCase

from apps.inventory.models import InventoryMovement
from apps.inventory.services import record_stock_change
from apps.products.models import Product, ProductVariant
from apps.shopify.models import ShopifyWebhookEvent
from apps.shopify.services.product_sync import ProductSyncService
from apps.shopify.webhooks.handlers import handle_inventory_update, handle_product_update
from apps.shops.models import Shop

Source = InventoryMovement.Source
FETCH = "apps.shopify.webhooks.handlers.get_shopify_product"


def graphql_product(quantities, updated_at="2026-12-03T09:00:00Z"):
    return {
        "id": "gid://shopify/Product/42",
        "title": "Zelt",
        "handle": "zelt",
        "updatedAt": updated_at,
        "variants": [
            {
                "id": f"gid://shopify/ProductVariant/{n}",
                "price": "10",
                "inventoryQuantity": quantity,
            }
            for n, quantity in enumerate(quantities, start=1)
        ],
    }


class StockFixtureMixin:
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="stock.myshopify.com")
        product = Product.objects.create(
            shop=self.shop, shopify_product_id="gid://shopify/Product/1", name="P", slug="p"
        )
        self.variant = ProductVariant.objects.create(
            shop=self.shop,
            product=product,
            shopify_variant_id="gid://shopify/ProductVariant/100",
            title="Default",
            price="10",
            inventory_quantity=7,
        )


class RecordStockChangeTests(StockFixtureMixin, TestCase):
    def test_change_updates_the_variant_and_records_the_movement(self):
        movement = record_stock_change(self.variant, 3, source=Source.MANUAL)

        self.variant.refresh_from_db()
        self.assertEqual(self.variant.inventory_quantity, 3)
        self.assertEqual(movement.previous_quantity, 7)
        self.assertEqual(movement.new_quantity, 3)
        self.assertEqual(movement.delta, -4)
        self.assertEqual(movement.source, Source.MANUAL)
        self.assertEqual(movement.shop, self.shop)
        self.assertEqual(movement.variant, self.variant)
        self.assertIsNotNone(movement.created_at)

    def test_caller_instance_is_updated_too(self):
        record_stock_change(self.variant, 12, source=Source.SYNC)

        self.assertEqual(self.variant.inventory_quantity, 12)

    def test_unchanged_quantity_records_nothing(self):
        self.assertIsNone(record_stock_change(self.variant, 7, source=Source.SYNC))
        self.assertFalse(InventoryMovement.objects.exists())

    def test_every_source_is_accepted(self):
        for quantity, source in enumerate(Source.values, start=20):
            with self.subTest(source=source):
                movement = record_stock_change(self.variant, quantity, source=source)
                self.assertEqual(movement.source, source)

    def test_unknown_source_is_rejected(self):
        with self.assertRaises(ValueError):
            record_stock_change(self.variant, 1, source="guess")
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.inventory_quantity, 7)

    def test_quantity_must_be_a_whole_number(self):
        for bad in ("5", 2.5, None, True):
            with self.subTest(value=bad):
                with self.assertRaises(ValueError):
                    record_stock_change(self.variant, bad, source=Source.MANUAL)

    def test_failure_rolls_back_the_quantity_change(self):
        with patch.object(InventoryMovement.objects, "create", side_effect=RuntimeError("db down")):
            with self.assertRaises(RuntimeError):
                record_stock_change(self.variant, 1, source=Source.MANUAL)

        self.variant.refresh_from_db()
        self.assertEqual(self.variant.inventory_quantity, 7)
        self.assertFalse(InventoryMovement.objects.exists())

    def test_webhook_event_is_linked(self):
        event = ShopifyWebhookEvent.objects.create(
            shop=self.shop, webhook_id="w1", topic="inventory_levels/update",
            shop_domain=self.shop.domain, payload={},
        )

        movement = record_stock_change(self.variant, 2, source=Source.WEBHOOK, webhook_event=event)

        self.assertEqual(movement.webhook_event, event)

    def test_history_is_kept_when_the_webhook_event_is_purged(self):
        event = ShopifyWebhookEvent.objects.create(
            shop=self.shop, webhook_id="w1", topic="inventory_levels/update",
            shop_domain=self.shop.domain, payload={},
        )
        movement = record_stock_change(self.variant, 2, source=Source.WEBHOOK, webhook_event=event)

        event.delete()  # retention cleanup (V2-31)

        movement.refresh_from_db()
        self.assertIsNone(movement.webhook_event)


class AppendOnlyTests(StockFixtureMixin, TestCase):
    def test_saved_movement_cannot_be_changed(self):
        movement = record_stock_change(self.variant, 3, source=Source.MANUAL)
        movement.new_quantity = 99

        with self.assertRaises(ValueError):
            movement.save()

    def test_movement_cannot_be_deleted_through_the_model(self):
        movement = record_stock_change(self.variant, 3, source=Source.MANUAL)

        with self.assertRaises(ValueError):
            movement.delete()

    def test_admin_is_read_only(self):
        model_admin = admin.site._registry[InventoryMovement]
        request = RequestFactory().get("/")

        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request))
        self.assertFalse(model_admin.has_delete_permission(request))


class SyncRecordsMovementsTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="sync.myshopify.com")

    def sync(self, quantities, **kwargs):
        return ProductSyncService(product_service=object(), shop=self.shop, **kwargs).sync_product(
            graphql_product(quantities)
        )

    def test_first_sync_records_the_starting_stock(self):
        self.sync([7, 0])

        movement = InventoryMovement.objects.get()  # zero stock records nothing
        self.assertEqual((movement.previous_quantity, movement.new_quantity), (0, 7))
        self.assertEqual(movement.source, Source.SYNC)

    def test_later_sync_records_only_changes(self):
        self.sync([7, 4])

        self.sync([5, 4])

        latest = InventoryMovement.objects.order_by("-pk").first()
        self.assertEqual(InventoryMovement.objects.count(), 3)
        self.assertEqual((latest.previous_quantity, latest.new_quantity, latest.delta), (7, 5, -2))
        self.assertEqual(ProductVariant.objects.get(shopify_variant_id__endswith="/1")
                         .inventory_quantity, 5)

    @patch(FETCH)
    def test_product_webhook_records_source_and_event(self, fetch):
        fetch.return_value = graphql_product([9])
        event = ShopifyWebhookEvent.objects.create(
            shop=self.shop, webhook_id="w2", topic="products/update",
            shop_domain=self.shop.domain,
            payload={"id": 42, "updated_at": "2026-12-03T09:00:00Z"},
        )

        handle_product_update(event)

        movement = InventoryMovement.objects.get()
        self.assertEqual(movement.source, Source.WEBHOOK)
        self.assertEqual(movement.webhook_event, event)

    def test_inventory_webhook_records_source_and_event(self):
        # V2-07: inventory webhooks update one variant (no full sync any more).
        from apps.shopify.services.inventory_sync import InventoryItemSnapshot

        self.sync([2])
        ProductVariant.objects.update(shopify_inventory_item_id="gid://shopify/InventoryItem/5")
        event = ShopifyWebhookEvent.objects.create(
            shop=self.shop, webhook_id="w3", topic="inventory_levels/update",
            shop_domain=self.shop.domain, payload={"inventory_item_id": 5},
        )
        snapshot = InventoryItemSnapshot(
            inventory_item_id="gid://shopify/InventoryItem/5",
            variant_id="gid://shopify/ProductVariant/1",
            inventory_quantity=4,
        )

        with patch(
            "apps.shopify.services.inventory_sync.fetch_inventory_item", return_value=snapshot
        ):
            handle_inventory_update(event)

        movement = InventoryMovement.objects.order_by("-pk").first()
        self.assertEqual((movement.previous_quantity, movement.new_quantity), (2, 4))
        self.assertEqual(movement.source, Source.WEBHOOK)
        self.assertEqual(movement.webhook_event, event)
