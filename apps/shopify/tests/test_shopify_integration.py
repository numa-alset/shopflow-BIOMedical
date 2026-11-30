#Command to run the integration tests:
# $env:RUN_SHOPIFY_INTEGRATION_TESTS="1"

# python manage.py test apps.shopify.tests.test_shopify_integration --verbosity 2

import os
import unittest

from django.test import TestCase

from apps.products.models import Product, ProductVariant
from apps.shops.models import Shop
from apps.shopify.client import ShopifyClient
from apps.shopify.services.product_sync import (
    ShopifyProductService,
    ProductSyncService,
)


RUN_SHOPIFY_INTEGRATION_TESTS = (
    os.getenv("RUN_SHOPIFY_INTEGRATION_TESTS") == "1"
)
SHOPIFY_TEST_SHOP_DOMAIN = os.getenv("SHOPIFY_TEST_SHOP_DOMAIN", "").strip()


@unittest.skipUnless(
    RUN_SHOPIFY_INTEGRATION_TESTS,
    "Set RUN_SHOPIFY_INTEGRATION_TESTS=1 to run Shopify integration tests.",
)
class ShopifyConnectionIntegrationTests(TestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()

        if not SHOPIFY_TEST_SHOP_DOMAIN:
            raise unittest.SkipTest(
                "Set SHOPIFY_TEST_SHOP_DOMAIN to run Shopify integration tests."
            )
        cls.shop = Shop.objects.create(
            name="Shopify Integration Test Shop",
            domain=SHOPIFY_TEST_SHOP_DOMAIN,
        )
        # Use a separate name to avoid Django's self.client.
        cls.shopify_client = ShopifyClient(shop=cls.shop)

    def test_real_shopify_connection(self):
        shop = self.shopify_client.test_connection()

        self.assertTrue(shop["name"])
        self.assertTrue(shop["myshopifyDomain"])

    def test_retrieve_real_products(self):
        service = ShopifyProductService(
            client=self.shopify_client
        )

        products = service.get_products()

        self.assertGreater(len(products), 0)

        for product in products:
            self.assertTrue(product["id"])
            self.assertTrue(product["title"])
            self.assertIn("variants", product)

            for variant in product["variants"]:
                self.assertTrue(variant["id"])
                self.assertIsNotNone(variant["price"])
                self.assertIn("inventoryQuantity", variant)

    def test_real_shopify_product_sync(self):
        product_service = ShopifyProductService(
            client=self.shopify_client
        )

        sync_service = ProductSyncService(
            product_service=product_service,
            shop=self.shop,
        )

        result = sync_service.sync_products()

        self.assertTrue(result["success"])

        total_synced = (
            result["products_created"]
            + result["products_updated"]
        )

        self.assertGreater(total_synced, 0)

        # Verify Shopify products against the test database.
        shopify_products = product_service.get_products()

        for shopify_product in shopify_products:
            database_product = Product.objects.get(
                shop=self.shop,
                shopify_product_id=shopify_product["id"],
            )

            self.assertEqual(
                database_product.name,
                shopify_product["title"],
            )

            for shopify_variant in shopify_product["variants"]:
                database_variant = ProductVariant.objects.get(
                    shop=self.shop,
                    shopify_variant_id=shopify_variant["id"],
                )

                self.assertEqual(
                    database_variant.inventory_quantity,
                    shopify_variant["inventoryQuantity"],
                )

                expected_inventory_item_id = (
                    shopify_variant.get("inventoryItem") or {}
                ).get("id")

                self.assertEqual(
                    database_variant.shopify_inventory_item_id,
                    expected_inventory_item_id,
                )
