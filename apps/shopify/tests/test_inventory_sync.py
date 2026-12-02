"""Targeted inventory-level synchronization (V2-07)."""

from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.test import TestCase
from django.utils.dateparse import parse_datetime

from apps.inventory.models import InventoryMovement
from apps.products.models import Product, ProductVariant
from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shopify.services.inventory_sync import InventoryItemSnapshot
from apps.shopify.webhooks.handlers import handle_inventory_update
from apps.shops.models import Shop

FETCH = "apps.shopify.services.inventory_sync.fetch_inventory_item"
ITEM_GID = "gid://shopify/InventoryItem/808950810"
VARIANT_GID = "gid://shopify/ProductVariant/4201"


def payload(available=6, updated_at="2026-12-03T10:00:00Z", item_id=808950810):
    return {
        "inventory_item_id": item_id,
        "location_id": 905684977,
        "available": available,
        "updated_at": updated_at,
        "admin_graphql_api_id": "gid://shopify/InventoryLevel/905684977?inventory_item_id=1",
    }


def snapshot(total, variant_id=VARIANT_GID, item_id=ITEM_GID):
    return InventoryItemSnapshot(
        inventory_item_id=item_id, variant_id=variant_id, inventory_quantity=total
    )


class InventorySyncTestCase(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="inventory.myshopify.com")
        self.product = Product.objects.create(
            shop=self.shop, shopify_product_id="gid://shopify/Product/42", name="Zelt", slug="zelt"
        )
        self.variant = ProductVariant.objects.create(
            shop=self.shop,
            product=self.product,
            shopify_variant_id=VARIANT_GID,
            shopify_inventory_item_id=ITEM_GID,
            title="Default",
            price="10",
            inventory_quantity=10,
        )
        self._counter = 0

    def event(self, body):
        self._counter += 1
        return ShopifyWebhookEvent.objects.create(
            shop=self.shop,
            webhook_id=f"inv-{self._counter}",
            topic="inventory_levels/update",
            shop_domain=self.shop.domain,
            payload=body,
        )


class TargetedUpdateTests(InventorySyncTestCase):
    @patch(FETCH)
    def test_known_item_updates_only_that_variant(self, fetch):
        other = ProductVariant.objects.create(
            shop=self.shop, product=self.product, shopify_variant_id="gid://shopify/ProductVariant/9",
            title="Other", price="10", inventory_quantity=50,
        )
        fetch.return_value = snapshot(6)
        event = self.event(payload())

        result = handle_inventory_update(event)

        self.assertEqual(result["action"], "updated")
        self.variant.refresh_from_db()
        other.refresh_from_db()
        self.assertEqual(self.variant.inventory_quantity, 6)
        self.assertEqual(other.inventory_quantity, 50)
        self.assertEqual(
            self.variant.shopify_inventory_updated_at,
            parse_datetime("2026-12-03T10:00:00+00:00"),
        )
        movement = InventoryMovement.objects.get()
        self.assertEqual((movement.previous_quantity, movement.new_quantity), (10, 6))
        self.assertEqual(movement.source, InventoryMovement.Source.WEBHOOK)
        self.assertEqual(movement.webhook_event, event)
        fetch.assert_called_once_with(self.shop, ITEM_GID)

    @patch(FETCH)
    def test_total_across_locations_is_used_not_the_single_location_value(self, fetch):
        # The payload's `available` is one location; the variant holds the total.
        fetch.return_value = snapshot(14)

        handle_inventory_update(self.event(payload(available=3)))

        self.variant.refresh_from_db()
        self.assertEqual(self.variant.inventory_quantity, 14)

    @patch("apps.shopify.services.product_sync.ProductSyncService.sync_products")
    @patch(FETCH, return_value=snapshot(6))
    def test_no_full_catalog_sync_any_more(self, fetch, sync_products):
        handle_inventory_update(self.event(payload()))

        sync_products.assert_not_called()

    @patch(FETCH)
    def test_duplicate_event_records_one_movement(self, fetch):
        fetch.return_value = snapshot(6)

        handle_inventory_update(self.event(payload()))
        result = handle_inventory_update(self.event(payload()))

        self.assertEqual(result["action"], "unchanged")
        self.assertEqual(InventoryMovement.objects.count(), 1)


class SkippedUpdateTests(InventorySyncTestCase):
    @patch(FETCH)
    def test_older_event_is_skipped_without_calling_shopify(self, fetch):
        self.variant.shopify_inventory_updated_at = parse_datetime("2026-12-03T10:05:00+00:00")
        self.variant.save()

        result = handle_inventory_update(self.event(payload(updated_at="2026-12-03T10:00:00Z")))

        self.assertEqual(result["action"], "skipped_stale")
        fetch.assert_not_called()
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.inventory_quantity, 10)

    @patch(FETCH)
    def test_deleted_variant_is_ignored_without_calling_shopify(self, fetch):
        self.variant.is_deleted = True
        self.variant.save()

        result = handle_inventory_update(self.event(payload()))

        self.assertEqual(result["action"], "skipped_deleted")
        fetch.assert_not_called()
        self.assertFalse(InventoryMovement.objects.exists())

    @patch(FETCH, return_value=None)
    def test_item_deleted_in_shopify_is_skipped(self, fetch):
        result = handle_inventory_update(self.event(payload()))

        self.assertEqual(result["action"], "skipped_missing_in_shopify")
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.inventory_quantity, 10)


class UnknownItemTests(InventorySyncTestCase):
    @patch(FETCH)
    def test_item_unknown_locally_is_matched_by_variant_and_backfilled(self, fetch):
        self.variant.shopify_inventory_item_id = None
        self.variant.save()
        fetch.return_value = snapshot(4)

        result = handle_inventory_update(self.event(payload()))

        self.assertEqual(result["action"], "updated")
        self.variant.refresh_from_db()
        self.assertEqual(self.variant.shopify_inventory_item_id, ITEM_GID)
        self.assertEqual(self.variant.inventory_quantity, 4)

    @patch(FETCH)
    def test_item_unknown_everywhere_succeeds_with_a_warning(self, fetch):
        fetch.return_value = snapshot(4, variant_id="gid://shopify/ProductVariant/999",
                                      item_id="gid://shopify/InventoryItem/1")

        with self.assertLogs("apps.shopify.services.inventory_sync", "WARNING"):
            result = handle_inventory_update(self.event(payload(item_id=1)))

        self.assertEqual(result["action"], "skipped_unknown_variant")
        self.assertFalse(InventoryMovement.objects.exists())


class WorkerIntegrationTests(InventorySyncTestCase):
    def run_worker(self):
        call_command("process_shopify_webhooks", stdout=StringIO())

    @patch(FETCH, return_value=snapshot(2))
    def test_inventory_event_succeeds(self, fetch):
        event = self.event(payload())

        self.run_worker()

        event.refresh_from_db()
        self.assertEqual(event.status, WebhookEventStatus.SUCCEEDED)

    @patch(FETCH)
    def test_payload_without_inventory_item_goes_to_dead(self, fetch):
        event = self.event({"available": 3})

        self.run_worker()

        event.refresh_from_db()
        self.assertEqual(event.status, WebhookEventStatus.DEAD)
        fetch.assert_not_called()


class FetchInventoryItemTests(TestCase):
    """The GraphQL lookup itself."""

    def test_snapshot_is_built_from_graphql(self):
        from apps.shopify.services.inventory_sync import fetch_inventory_item

        shop = Shop.objects.create(name="S", domain="fetch.myshopify.com")
        client = patch("apps.shopify.services.inventory_sync.ShopifyClient").start()
        self.addCleanup(patch.stopall)
        client.return_value.graphql.return_value = {
            "inventoryItem": {
                "id": ITEM_GID,
                "variant": {"id": VARIANT_GID, "inventoryQuantity": 17},
            }
        }

        result = fetch_inventory_item(shop, ITEM_GID)

        self.assertEqual(result, snapshot(17))
        client.return_value.graphql.assert_called_once()
        self.assertEqual(client.return_value.graphql.call_args.args[1], {"id": ITEM_GID})

    def test_missing_item_returns_none(self):
        from apps.shopify.services.inventory_sync import fetch_inventory_item

        shop = Shop.objects.create(name="S", domain="fetch2.myshopify.com")
        client = patch("apps.shopify.services.inventory_sync.ShopifyClient").start()
        self.addCleanup(patch.stopall)
        client.return_value.graphql.return_value = {"inventoryItem": None}

        self.assertIsNone(fetch_inventory_item(shop, ITEM_GID))
