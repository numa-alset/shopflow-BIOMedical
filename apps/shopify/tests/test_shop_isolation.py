import base64
import hashlib
import hmac
import json

from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.orders.models import Order
from apps.products.models import Product, ProductVariant
from apps.shopify.models import ShopifyWebhookEvent
from apps.shopify.services.order_payloads import order_from_webhook
from apps.shopify.services.order_sync import OrderSyncService
from apps.shopify.services.product_sync import ProductSyncService
from apps.shops.models import Shop


@override_settings(SHOPIFY_CLIENT_SECRET="shopify-test-secret")
class ShopifyWebhookShopIsolationTests(APITestCase):
    def setUp(self):
        self.url = reverse("shopify-webhook-receiver")
        self.payload = {"id": 12345, "note": "shop-scoped event"}
        self.body = json.dumps(self.payload).encode("utf-8")
        self.shop = Shop.objects.create(
            name="Webhook Shop",
            domain="webhook-shop.myshopify.com",
        )

    def signed_headers(self, domain, webhook_id="event-1"):
        digest = hmac.new(
            b"shopify-test-secret",
            self.body,
            hashlib.sha256,
        ).digest()
        return {
            "HTTP_X_SHOPIFY_HMAC_SHA256": base64.b64encode(
                digest
            ).decode("utf-8"),
            "HTTP_X_SHOPIFY_TOPIC": "orders/create",
            "HTTP_X_SHOPIFY_SHOP_DOMAIN": domain,
            "HTTP_X_SHOPIFY_WEBHOOK_ID": webhook_id,
            "content_type": "application/json",
        }

    def test_valid_webhook_is_associated_with_its_shop(self):
        response = self.client.post(
            self.url,
            self.body,
            **self.signed_headers(self.shop.domain),
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        event = ShopifyWebhookEvent.objects.get()
        self.assertEqual(event.shop, self.shop)

    def test_webhook_from_unknown_shop_is_not_stored(self):
        response = self.client.post(
            self.url,
            self.body,
            **self.signed_headers("unknown.myshopify.com"),
        )

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertFalse(ShopifyWebhookEvent.objects.exists())

    def test_same_webhook_id_can_exist_for_different_shops(self):
        other_shop = Shop.objects.create(
            name="Other Webhook Shop",
            domain="other-webhook-shop.myshopify.com",
        )

        first = self.client.post(
            self.url,
            self.body,
            **self.signed_headers(self.shop.domain),
        )
        second = self.client.post(
            self.url,
            self.body,
            **self.signed_headers(other_shop.domain),
        )

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(ShopifyWebhookEvent.objects.count(), 2)


class ShopifyScopedSyncTests(TestCase):
    def setUp(self):
        self.shops = [
            Shop.objects.create(
                name=f"Sync Shop {index}",
                domain=f"sync-shop-{index}.myshopify.com",
            )
            for index in (1, 2)
        ]

    def test_product_sync_keeps_identical_shopify_ids_separate(self):
        payload = {
            "id": "gid://shopify/Product/10",
            "title": "Shared Product",
            "handle": "shared-product",
            "variants": [{
                "id": "gid://shopify/ProductVariant/20",
                "title": "Default",
                "sku": "SHARED-SKU",
                "price": "12.00",
                "inventoryQuantity": 3,
                "inventoryItem": {
                    "id": "gid://shopify/InventoryItem/30",
                },
            }],
        }

        for shop in self.shops:
            ProductSyncService(product_service=object(), shop=shop).sync_product(
                payload
            )

        self.assertEqual(Product.objects.filter(
            shop__in=self.shops,
            shopify_product_id=payload["id"],
        ).count(), 2)
        variants = ProductVariant.objects.filter(
            shop__in=self.shops,
            shopify_variant_id=payload["variants"][0]["id"],
        )
        self.assertEqual(variants.count(), 2)
        self.assertCountEqual(
            variants.values_list("shop_id", flat=True),
            [shop.pk for shop in self.shops],
        )

    def test_order_sync_matches_variants_only_within_its_shop(self):
        variants = {}
        for shop in self.shops:
            product = Product.objects.create(
                shop=shop,
                shopify_product_id="gid://shopify/Product/10",
                name="Shared Product",
                slug="shared-product",
            )
            variants[shop.pk] = ProductVariant.objects.create(
                product=product,
                shopify_variant_id="gid://shopify/ProductVariant/20",
                title="Default",
                price="12.00",
            )
        payload = {
            "id": 40,
            "admin_graphql_api_id": "gid://shopify/Order/40",
            "total_price": "12.00",
            "line_items": [{
                "variant_id": 20,
                "quantity": 1,
                "price": "12.00",
            }],
        }

        orders = [
            OrderSyncService(shop=shop).sync_order_data(order_from_webhook(payload)).order
            for shop in self.shops
        ]

        self.assertEqual(Order.objects.filter(shop__in=self.shops).count(), 2)
        for order, shop in zip(orders, self.shops):
            self.assertEqual(order.shop, shop)
            self.assertEqual(order.items.get().variant, variants[shop.pk])
