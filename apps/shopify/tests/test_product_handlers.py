"""Separate products/create and products/update handling (V2-05)."""

from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.utils.dateparse import parse_datetime

from apps.products.models import Product, ProductVariant
from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shopify.services.product_payloads import (
    InvalidShopifyProductData,
    product_from_graphql,
    product_reference_from_webhook,
)
from apps.shopify.services.product_sync import ProductSyncService
from apps.shopify.webhooks.handlers import (
    handle_product_create,
    handle_product_update,
    process_webhook_event,
)
from apps.shops.models import Shop

FETCH = "apps.shopify.webhooks.handlers.get_shopify_product"
PRODUCT_GID = "gid://shopify/Product/42"


def graphql_product(updated_at="2026-12-02T10:00:00Z", title="Zelt", variants=None):
    return {
        "id": PRODUCT_GID,
        "title": title,
        "handle": "zelt",
        "descriptionHtml": "<p>Tent</p>",
        "status": "ACTIVE",
        "updatedAt": updated_at,
        "variants": variants
        if variants is not None
        else [
            {
                "id": "gid://shopify/ProductVariant/4201",
                "title": "Default",
                "sku": "Z-1",
                "price": "99.50",
                "inventoryQuantity": 7,
                "inventoryItem": {"id": "gid://shopify/InventoryItem/4201"},
            }
        ],
    }


def webhook_payload(updated_at="2026-12-02T10:00:00Z", **extra):
    return {
        "id": 42,
        "admin_graphql_api_id": PRODUCT_GID,
        "title": "Zelt",
        "updated_at": updated_at,
        **extra,
    }


class ProductPayloadNormalizationTests(TestCase):
    def test_graphql_product_is_normalized(self):
        data = product_from_graphql(graphql_product())

        self.assertEqual(data.shopify_id, PRODUCT_GID)
        self.assertEqual(data.title, "Zelt")
        self.assertEqual(data.slug, "zelt")
        self.assertEqual(data.status, "ACTIVE")
        self.assertEqual(data.updated_at, parse_datetime("2026-12-02T10:00:00+00:00"))
        variant = data.variants[0]
        self.assertEqual(variant.price, Decimal("99.50"))
        self.assertEqual(variant.inventory_quantity, 7)
        self.assertEqual(variant.inventory_item_id, "gid://shopify/InventoryItem/4201")

    def test_missing_optional_variant_fields_get_defaults(self):
        data = product_from_graphql(
            graphql_product(variants=[{"id": "gid://shopify/ProductVariant/1", "price": "5"}])
        )

        variant = data.variants[0]
        self.assertEqual(variant.title, "Default")
        self.assertEqual(variant.sku, "")
        self.assertEqual(variant.inventory_quantity, 0)
        self.assertIsNone(variant.inventory_item_id)

    def test_invalid_graphql_data_is_rejected(self):
        cases = {
            "missing id": {**graphql_product(), "id": ""},
            "missing title": {**graphql_product(), "title": None},
            "missing handle": {**graphql_product(), "handle": ""},
            "bad updatedAt": {**graphql_product(), "updatedAt": "yesterday"},
            "variant without id": graphql_product(variants=[{"price": "1"}]),
            "bad price": graphql_product(variants=[{"id": "v", "price": "abc"}]),
            "negative price": graphql_product(variants=[{"id": "v", "price": "-1"}]),
            "bad inventory policy": graphql_product(
                variants=[{"id": "v", "price": "1", "inventoryPolicy": "SOMETIMES"}]
            ),
            "not a product": ["nope"],
        }
        for name, payload in cases.items():
            with self.subTest(name):
                with self.assertRaises(InvalidShopifyProductData):
                    product_from_graphql(payload)

    def test_invalid_data_is_a_validation_error_and_a_value_error(self):
        # ValidationError → not retried; ValueError → existing callers keep working.
        error = InvalidShopifyProductData("bad")
        self.assertIsInstance(error, ValidationError)
        self.assertIsInstance(error, ValueError)

    def test_webhook_reference_prefers_the_graphql_id(self):
        ref = product_reference_from_webhook(webhook_payload())

        self.assertEqual(ref.shopify_id, PRODUCT_GID)
        self.assertEqual(ref.updated_at, parse_datetime("2026-12-02T10:00:00+00:00"))

    def test_webhook_reference_builds_the_gid_from_a_numeric_id(self):
        ref = product_reference_from_webhook({"id": 42})

        self.assertEqual(ref.shopify_id, PRODUCT_GID)
        self.assertIsNone(ref.updated_at)

    def test_webhook_reference_without_id_is_rejected(self):
        for payload in ({}, {"id": None}, {"id": "abc"}, "not a dict"):
            with self.subTest(payload=payload):
                with self.assertRaises(InvalidShopifyProductData):
                    product_reference_from_webhook(payload)


class ProductHandlerTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="handlers.myshopify.com")
        self._counter = 0

    def event(self, topic, payload=None):
        self._counter += 1
        return ShopifyWebhookEvent.objects.create(
            shop=self.shop,
            webhook_id=f"wh-{self._counter}",
            topic=topic,
            shop_domain=self.shop.domain,
            payload=payload if payload is not None else webhook_payload(),
        )

    def sync_existing(self, **kwargs):
        ProductSyncService(product_service=object(), shop=self.shop).sync_product(
            graphql_product(**kwargs)
        )

    @patch(FETCH)
    def test_create_adds_a_new_product(self, fetch):
        fetch.return_value = graphql_product()

        result = handle_product_create(self.event("products/create"))

        self.assertEqual(result["action"], "created")
        product = Product.objects.get()
        self.assertEqual(product.name, "Zelt")
        self.assertEqual(product.variants.get().price, Decimal("99.50"))
        fetch.assert_called_once_with(PRODUCT_GID, shop=self.shop)

    @patch(FETCH)
    def test_create_for_an_existing_product_updates_it(self, fetch):
        self.sync_existing(title="Old title")
        fetch.return_value = graphql_product(updated_at="2026-12-02T10:05:00Z", title="New")

        result = handle_product_create(
            self.event("products/create", webhook_payload("2026-12-02T10:05:00Z"))
        )

        self.assertEqual(result["action"], "updated")
        self.assertEqual(Product.objects.count(), 1)
        self.assertEqual(Product.objects.get().name, "New")

    @patch(FETCH)
    def test_update_changes_an_existing_product(self, fetch):
        self.sync_existing(title="Old title")
        fetch.return_value = graphql_product(updated_at="2026-12-02T10:05:00Z", title="New")

        result = handle_product_update(
            self.event("products/update", webhook_payload("2026-12-02T10:05:00Z"))
        )

        self.assertEqual(result["action"], "updated")
        self.assertEqual(Product.objects.get().name, "New")

    @patch(FETCH)
    def test_update_for_a_missing_product_creates_it(self, fetch):
        fetch.return_value = graphql_product()

        result = handle_product_update(self.event("products/update"))

        self.assertEqual(result["action"], "created")
        self.assertTrue(Product.objects.filter(shopify_product_id=PRODUCT_GID).exists())

    @patch(FETCH)
    def test_stale_webhook_is_skipped_without_calling_shopify(self, fetch):
        self.sync_existing(updated_at="2026-12-02T10:05:00Z", title="Newer")

        result = handle_product_update(
            self.event("products/update", webhook_payload("2026-12-02T10:00:00Z"))
        )

        self.assertEqual(result["action"], "skipped_stale")
        fetch.assert_not_called()
        self.assertEqual(Product.objects.get().name, "Newer")

    @patch(FETCH, return_value=None)
    def test_product_deleted_in_shopify_meanwhile_is_skipped(self, fetch):
        for topic, handler in (
            ("products/create", handle_product_create),
            ("products/update", handle_product_update),
        ):
            with self.subTest(topic=topic):
                result = handler(self.event(topic))

                self.assertEqual(result["action"], "skipped_missing_in_shopify")
        self.assertFalse(Product.objects.exists())

    @patch(FETCH)
    def test_variant_removed_in_shopify_is_soft_deleted(self, fetch):
        self.sync_existing(
            variants=[
                {"id": "gid://shopify/ProductVariant/1", "price": "1"},
                {"id": "gid://shopify/ProductVariant/2", "price": "2"},
            ]
        )
        fetch.return_value = graphql_product(
            updated_at="2026-12-02T10:05:00Z",
            variants=[{"id": "gid://shopify/ProductVariant/1", "price": "1"}],
        )

        result = handle_product_update(
            self.event("products/update", webhook_payload("2026-12-02T10:05:00Z"))
        )

        self.assertEqual(result["variants_soft_deleted"], 1)
        # Soft-deleted (V2-06), not removed: order history may reference it.
        self.assertEqual(ProductVariant.objects.count(), 2)
        self.assertEqual(ProductVariant.objects.alive().count(), 1)

    @patch(FETCH)
    def test_topics_are_dispatched_to_their_own_handler(self, fetch):
        fetch.return_value = graphql_product()

        with patch(
            "apps.shopify.webhooks.handlers.handle_product_create", wraps=handle_product_create
        ) as create, patch(
            "apps.shopify.webhooks.handlers.handle_product_update", wraps=handle_product_update
        ) as update:
            process_webhook_event(self.event("products/create"))
            process_webhook_event(self.event("products/update"))

        create.assert_called_once()
        update.assert_called_once()


class ProductHandlerFailureTests(TestCase):
    """Bad data is not retried: the worker sends the event straight to dead."""

    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="bad.myshopify.com")

    def run_event(self, payload):
        event = ShopifyWebhookEvent.objects.create(
            shop=self.shop,
            webhook_id="wh-bad",
            topic="products/update",
            shop_domain=self.shop.domain,
            payload=payload,
        )
        call_command("process_shopify_webhooks", stdout=StringIO())
        event.refresh_from_db()
        return event

    @patch(FETCH)
    def test_webhook_without_product_id_goes_to_dead(self, fetch):
        event = self.run_event({"title": "no id"})

        self.assertEqual(event.status, WebhookEventStatus.DEAD)
        self.assertEqual(event.attempts, 1)
        fetch.assert_not_called()

    @patch(FETCH)
    def test_invalid_product_data_from_shopify_goes_to_dead(self, fetch):
        fetch.return_value = graphql_product(variants=[{"id": "v", "price": "abc"}])

        event = self.run_event(webhook_payload())

        self.assertEqual(event.status, WebhookEventStatus.DEAD)
        self.assertFalse(Product.objects.exists())


class NegativeStockTests(TestCase):
    """Oversold stock is valid Shopify data (V2-37): it is stored, never sent to dead."""

    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="oversold.myshopify.com")

    def oversold_variant(self, **extra):
        return {
            "id": "gid://shopify/ProductVariant/4201",
            "title": "Default",
            "sku": "Z-1",
            "price": "99.50",
            "inventoryQuantity": -3,
            "inventoryPolicy": "CONTINUE",
            "inventoryItem": {"id": "gid://shopify/InventoryItem/4201", "tracked": True},
            **extra,
        }

    def test_negative_quantity_and_policy_are_parsed(self):
        data = product_from_graphql(graphql_product(variants=[self.oversold_variant()]))

        variant = data.variants[0]
        self.assertEqual(variant.inventory_quantity, -3)
        self.assertEqual(variant.inventory_policy, "CONTINUE")
        self.assertTrue(variant.inventory_tracked)

    def test_untracked_item_is_parsed(self):
        data = product_from_graphql(
            graphql_product(
                variants=[self.oversold_variant(inventoryItem={"id": "i", "tracked": False})]
            )
        )

        self.assertFalse(data.variants[0].inventory_tracked)

    @patch(FETCH)
    def test_products_update_with_oversold_variant_is_processed(self, fetch):
        fetch.return_value = graphql_product(variants=[self.oversold_variant()])
        event = ShopifyWebhookEvent.objects.create(
            shop=self.shop,
            webhook_id="wh-oversold",
            topic="products/update",
            shop_domain=self.shop.domain,
            payload=webhook_payload(),
        )

        call_command("process_shopify_webhooks", stdout=StringIO())

        event.refresh_from_db()
        self.assertEqual(event.status, WebhookEventStatus.SUCCEEDED)
        variant = ProductVariant.objects.get()
        self.assertEqual(variant.inventory_quantity, -3)
        self.assertEqual(variant.inventory_policy, "CONTINUE")
        self.assertEqual(variant.stock_status, "oversold")
        from apps.inventory.models import InventoryAlert

        self.assertEqual(
            InventoryAlert.objects.get(variant=variant, status="active").kind, "oversold"
        )
