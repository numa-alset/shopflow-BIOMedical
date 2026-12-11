from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase

from apps.orders.models import Order
from apps.products.models import Product, ProductVariant
from apps.shopify.services.order_sync import OrderSyncService


class OrderSyncServiceTests(TestCase):

    def setUp(self):
        self.service = OrderSyncService()
        self.payload = {
            "id": 456,
            "admin_graphql_api_id": "gid://shopify/Order/456",
            "email": "buyer@example.com",
            "currency": "CAD",
            "total_price": "25.00",
            "line_items": [
                {
                    "variant_id": 111,
                    "sku": "ORDER-SKU",
                    "title": "Purchased product",
                    "quantity": 2,
                    "price": "12.50",
                }
            ],
        }

    def test_syncs_order_and_matches_local_variant(self):
        product = Product.objects.create(
            shopify_product_id="gid://shopify/Product/1",
            name="Current product name",
            slug="current-product",
        )
        variant = ProductVariant.objects.create(
            shopify_variant_id="gid://shopify/ProductVariant/111",
            product=product,
            title="Default",
            sku="CURRENT-SKU",
            price=Decimal("15.00"),
        )

        order = self.service.sync_order(self.payload)
        item = order.items.get()

        self.assertEqual(order.shopify_order_id, "gid://shopify/Order/456")
        self.assertEqual(order.customer_email, "buyer@example.com")
        self.assertEqual(order.currency, "CAD")
        self.assertEqual(order.total, Decimal("25.00"))
        self.assertEqual(item.variant, variant)
        self.assertEqual(
            item.shopify_variant_id,
            "gid://shopify/ProductVariant/111",
        )
        self.assertEqual(item.sku_snapshot, "ORDER-SKU")
        self.assertEqual(item.product_title_snapshot, "Purchased product")
        self.assertEqual(item.unit_price, Decimal("12.50"))

    def test_syncs_line_item_without_local_variant(self):
        with self.assertLogs(
            "apps.shopify.services.order_sync",
            level="WARNING",
        ) as logs:
            order = self.service.sync_order(self.payload)

        item = order.items.get()

        self.assertIsNone(item.variant)
        self.assertEqual(item.shopify_variant_id, "gid://shopify/ProductVariant/111")
        self.assertIn("variant_id=gid://shopify/ProductVariant/111", logs.output[0])

    def test_rejects_negative_order_total(self):
        payload = {**self.payload, "total_price": "-1.00"}

        with self.assertRaises(ValidationError):
            self.service.sync_order(payload)

    def test_rejects_negative_line_item_price(self):
        payload = {
            **self.payload,
            "line_items": [
                {**self.payload["line_items"][0], "price": "-1.00"}
            ],
        }

        with self.assertRaises(ValidationError):
            self.service.sync_order(payload)

    def test_validates_customer_email_with_django_field(self):
        payload = {**self.payload, "email": "not-an-email"}

        with self.assertRaises(ValidationError):
            self.service.sync_order(payload)

    def test_repeated_sync_does_not_duplicate_order_or_items(self):
        first_order = self.service.sync_order(self.payload)
        second_order = self.service.sync_order(self.payload)

        self.assertEqual(first_order.pk, second_order.pk)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(first_order.items.count(), 1)


# ==================================================
# BULK ORDER SYNC (GraphQL)
# ==================================================

from apps.shopify.client import ShopifyAPIError  # noqa: E402
from apps.shopify.services.order_sync import (  # noqa: E402
    ORDER_LINE_ITEMS_QUERY,
    ORDERS_QUERY,
    ShopifyOrderService,
)


def graphql_line_item(variant_id=111, sku="SKU-1", price="12.50"):
    return {
        "node": {
            "title": "Purchased product",
            "name": "Purchased product - Default",
            "sku": sku,
            "quantity": 2,
            "variant": (
                {"id": f"gid://shopify/ProductVariant/{variant_id}"}
                if variant_id
                else None
            ),
            "originalUnitPriceSet": {"shopMoney": {"amount": price}},
        }
    }


def graphql_order(order_id, line_items=None, has_more_items=False,
                  total="25.0", email="buyer@example.com"):
    return {
        "node": {
            "id": f"gid://shopify/Order/{order_id}",
            "email": email,
            "currencyCode": "EUR",
            "totalPriceSet": {"shopMoney": {"amount": total}},
            "lineItems": {
                "edges": line_items or [graphql_line_item()],
                "pageInfo": {
                    "hasNextPage": has_more_items,
                    "endCursor": "items-1" if has_more_items else None,
                },
            },
        }
    }


class FakeShopifyClient:

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def graphql(self, query, variables=None):
        self.calls.append((query, variables))
        return self.responses.pop(0)


class ShopifyOrderServiceTests(TestCase):

    def test_paginates_orders_and_line_items(self):
        client = FakeShopifyClient([
            {
                "orders": {
                    "edges": [graphql_order(1, has_more_items=True)],
                    "pageInfo": {"hasNextPage": True, "endCursor": "o-1"},
                }
            },
            {
                "order": {
                    "lineItems": {
                        "edges": [graphql_line_item(222, sku="SKU-2")],
                        "pageInfo": {"hasNextPage": False},
                    }
                }
            },
            {
                "orders": {
                    "edges": [graphql_order(2)],
                    "pageInfo": {"hasNextPage": False},
                }
            },
        ])

        orders = ShopifyOrderService(client=client).get_orders()

        self.assertEqual(
            [order["admin_graphql_api_id"] for order in orders],
            ["gid://shopify/Order/1", "gid://shopify/Order/2"],
        )
        self.assertEqual(
            [item["sku"] for item in orders[0]["line_items"]],
            ["SKU-1", "SKU-2"],
        )
        self.assertEqual(
            [call[0] for call in client.calls],
            [ORDERS_QUERY, ORDER_LINE_ITEMS_QUERY, ORDERS_QUERY],
        )
        self.assertEqual(client.calls[1][1]["after"], "items-1")
        self.assertEqual(client.calls[2][1]["after"], "o-1")

    def test_maps_graphql_order_to_webhook_payload_shape(self):
        client = FakeShopifyClient([
            {
                "orders": {
                    "edges": [graphql_order(
                        7,
                        line_items=[graphql_line_item(variant_id=None)],
                    )],
                    "pageInfo": {"hasNextPage": False},
                }
            },
        ])

        [payload] = ShopifyOrderService(client=client).get_orders()

        self.assertEqual(payload, {
            "admin_graphql_api_id": "gid://shopify/Order/7",
            "email": "buyer@example.com",
            "currency": "EUR",
            "total_price": "25.0",
            "line_items": [{
                "variant_id": None,
                "sku": "SKU-1",
                "title": "Purchased product",
                "name": "Purchased product - Default",
                "quantity": 2,
                "price": "12.50",
            }],
        })

    def test_rejects_invalid_orders_response(self):
        client = FakeShopifyClient([{"orders": None}])

        with self.assertRaises(ShopifyAPIError):
            ShopifyOrderService(client=client).get_orders()

    def test_rejects_missing_pagination_cursor(self):
        client = FakeShopifyClient([
            {
                "orders": {
                    "edges": [],
                    "pageInfo": {"hasNextPage": True, "endCursor": None},
                }
            },
        ])

        with self.assertRaises(ShopifyAPIError):
            ShopifyOrderService(client=client).get_orders()


class MockShopifyOrderService:

    def __init__(self, orders):
        self.orders = orders

    def get_orders(self):
        return self.orders


class SyncOrdersTests(TestCase):

    @staticmethod
    def payload(order_id, **overrides):
        payload = {
            "admin_graphql_api_id": f"gid://shopify/Order/{order_id}",
            "email": "buyer@example.com",
            "currency": "EUR",
            "total_price": "25.0",
            "line_items": [{
                "variant_id": None,
                "sku": "SKU-1",
                "title": "Purchased product",
                "quantity": 2,
                "price": "12.50",
            }],
        }
        payload.update(overrides)
        return payload

    def test_creates_new_orders_and_skips_existing_ones(self):
        service = OrderSyncService(
            order_service=MockShopifyOrderService(
                [self.payload(1), self.payload(2)]
            )
        )
        service.sync_order(self.payload(1))

        result = service.sync_orders()

        self.assertEqual(result, {
            "success": True,
            "orders_created": 1,
            "orders_skipped": 1,
            "orders_failed": 0,
        })
        self.assertEqual(Order.objects.count(), 2)
        self.assertEqual(
            Order.objects.get(
                shopify_order_id="gid://shopify/Order/2"
            ).items.count(),
            1,
        )

    def test_invalid_order_is_counted_and_does_not_stop_sync(self):
        service = OrderSyncService(
            order_service=MockShopifyOrderService([
                self.payload(1, total_price="-1.00"),
                self.payload(2),
            ])
        )

        with self.assertLogs(
            "apps.shopify.services.order_sync",
            level="WARNING",
        ) as logs:
            result = service.sync_orders()

        self.assertEqual(result["orders_created"], 1)
        self.assertEqual(result["orders_failed"], 1)
        self.assertFalse(
            Order.objects.filter(
                shopify_order_id="gid://shopify/Order/1"
            ).exists()
        )
        self.assertIn("gid://shopify/Order/1", logs.output[0])

    def test_api_errors_propagate(self):
        class FailingOrderService:
            def get_orders(self):
                raise ShopifyAPIError("boom")

        service = OrderSyncService(order_service=FailingOrderService())

        with self.assertRaises(ShopifyAPIError):
            service.sync_orders()
