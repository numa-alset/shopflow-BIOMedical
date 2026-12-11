import logging
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.db import transaction

from apps.orders.models import Order, OrderItem
from apps.products.models import ProductVariant
from apps.shopify.client import ShopifyAPIError, ShopifyClient


logger = logging.getLogger(__name__)


# ==================================================
# GRAPHQL QUERIES
# ==================================================

LINE_ITEM_FIELDS = """
    edges {
        node {
            title
            name
            sku
            quantity
            variant {
                id
            }
            originalUnitPriceSet {
                shopMoney {
                    amount
                }
            }
        }
    }
    pageInfo {
        hasNextPage
        endCursor
    }
"""

ORDERS_QUERY = f"""
query GetOrders($first: Int!, $after: String) {{
    orders(first: $first, after: $after, sortKey: CREATED_AT) {{
        edges {{
            node {{
                id
                email
                currencyCode
                totalPriceSet {{
                    shopMoney {{
                        amount
                    }}
                }}
                lineItems(first: 100) {{
                    {LINE_ITEM_FIELDS}
                }}
            }}
        }}
        pageInfo {{
            hasNextPage
            endCursor
        }}
    }}
}}
"""

ORDER_LINE_ITEMS_QUERY = f"""
query GetOrderLineItems($orderId: ID!, $first: Int!, $after: String) {{
    order(id: $orderId) {{
        lineItems(first: $first, after: $after) {{
            {LINE_ITEM_FIELDS}
        }}
    }}
}}
"""


# ==================================================
# SHOPIFY ORDER RETRIEVAL
# ==================================================

class ShopifyOrderService:
    """
    Fetch orders from the Shopify Admin GraphQL API and return them in
    the same shape as the orders/create webhook payload, so that
    OrderSyncService.sync_order validates both sources the same way.
    """

    def __init__(self, client=None):
        self.client = client or ShopifyClient()

    def get_orders(self):
        orders = []
        cursor = None

        while True:
            data = self.client.graphql(
                ORDERS_QUERY,
                {"first": 50, "after": cursor},
            )

            connection = data.get("orders")
            if not isinstance(connection, dict):
                raise ShopifyAPIError("Invalid Shopify orders response.")

            for edge in connection.get("edges", []):
                order = edge["node"]
                line_items = self._get_all_line_items(order)
                orders.append(self._to_order_payload(order, line_items))

            page_info = connection.get("pageInfo", {})
            if not page_info.get("hasNextPage"):
                break

            cursor = page_info.get("endCursor")
            if not cursor:
                raise ShopifyAPIError(
                    "Order pagination returned no cursor."
                )

        return orders

    def _get_all_line_items(self, order):
        connection = order.get("lineItems") or {}
        line_items = [
            edge["node"] for edge in connection.get("edges", [])
        ]
        page_info = connection.get("pageInfo", {})

        while page_info.get("hasNextPage"):
            cursor = page_info.get("endCursor")
            if not cursor:
                raise ShopifyAPIError(
                    "Line item pagination returned no cursor."
                )

            data = self.client.graphql(
                ORDER_LINE_ITEMS_QUERY,
                {"orderId": order["id"], "first": 100, "after": cursor},
            )

            order_data = data.get("order")
            if not order_data:
                raise ShopifyAPIError(
                    f"Order {order['id']} was not found."
                )

            connection = order_data.get("lineItems") or {}
            line_items.extend(
                edge["node"] for edge in connection.get("edges", [])
            )
            page_info = connection.get("pageInfo", {})

        return line_items

    @staticmethod
    def _shop_amount(money_set):
        return ((money_set or {}).get("shopMoney") or {}).get("amount")

    @classmethod
    def _to_order_payload(cls, order, line_items):
        return {
            "admin_graphql_api_id": order.get("id"),
            "email": order.get("email"),
            "currency": order.get("currencyCode"),
            "total_price": cls._shop_amount(order.get("totalPriceSet")),
            "line_items": [
                {
                    "variant_id": (item.get("variant") or {}).get("id"),
                    "sku": item.get("sku"),
                    "title": item.get("title"),
                    "name": item.get("name"),
                    "quantity": item.get("quantity"),
                    "price": cls._shop_amount(
                        item.get("originalUnitPriceSet")
                    ),
                }
                for item in line_items
            ],
        }


# ==================================================
# ORDER SYNCHRONIZATION
# ==================================================

class OrderSyncService:

    def __init__(self, order_service=None):
        # Created lazily: the webhook handler only uses sync_order and
        # must not require Shopify API credentials.
        self._order_service = order_service

    @property
    def order_service(self):
        if self._order_service is None:
            self._order_service = ShopifyOrderService()
        return self._order_service

    def sync_orders(self):
        stats = {
            "success": True,
            "orders_created": 0,
            "orders_skipped": 0,
            "orders_failed": 0,
        }

        for shopify_order in self.order_service.get_orders():
            try:
                _, created = self._sync_order(shopify_order)
            except ValidationError as error:
                stats["orders_failed"] += 1
                logger.warning(
                    "Skipping invalid Shopify order %s: %s",
                    shopify_order.get("admin_graphql_api_id"),
                    "; ".join(error.messages),
                )
                continue

            if created:
                stats["orders_created"] += 1
            else:
                stats["orders_skipped"] += 1

        return stats

    def sync_order(self, shopify_order):
        order, _ = self._sync_order(shopify_order)
        return order

    @transaction.atomic
    def _sync_order(self, shopify_order):
        if not isinstance(shopify_order, dict):
            raise ValidationError("Shopify order payload must be an object.")

        shopify_order_id = self._shopify_gid(
            shopify_order.get("admin_graphql_api_id")
            or shopify_order.get("id"),
            "Order",
        )

        line_items = shopify_order.get("line_items")
        if not isinstance(line_items, list):
            raise ValidationError(
                "Shopify order payload must contain a line_items list."
            )

        total = self._decimal(shopify_order.get("total_price"), "total_price")
        currency = self._currency(shopify_order.get("currency", "EUR"))
        customer_email = self._customer_email(shopify_order)
        normalized_items = [
            self._normalize_line_item(item)
            for item in line_items
        ]

        order, created = Order.objects.get_or_create(
            shopify_order_id=shopify_order_id,
            defaults={
                "customer_email": customer_email,
                "currency": currency,
                "total": total,
            },
        )

        if not created:
            return order, False

        variant_ids = {
            item["shopify_variant_id"]
            for item in normalized_items
            if item["shopify_variant_id"]
        }
        variants = {
            variant.shopify_variant_id: variant
            for variant in ProductVariant.objects.filter(
                shopify_variant_id__in=variant_ids
            )
        }
        for variant_id in sorted(variant_ids - variants.keys()):
            logger.warning(
                "No local product variant matches Shopify order: "
                "order_id=%s variant_id=%s",
                shopify_order_id,
                variant_id,
            )

        OrderItem.objects.bulk_create(
            [
                OrderItem(
                    order=order,
                    variant=variants.get(item["shopify_variant_id"]),
                    **item,
                )
                for item in normalized_items
            ]
        )

        return order, True


# utility methods for validation and normalization of Shopify order data

    @staticmethod
    def _normalize_line_item(item):
        if not isinstance(item, dict):
            raise ValidationError("Each Shopify line item must be an object.")

        try:
            quantity = item["quantity"]
        except KeyError as error:
            raise ValidationError(
                "Shopify line item is missing quantity."
            ) from error

        if isinstance(quantity, bool) or not (
            isinstance(quantity, int)
            or isinstance(quantity, str) and quantity.isdecimal()
        ):
            raise ValidationError(
                "Shopify line item quantity must be a positive integer."
            )
        quantity = int(quantity)
        if quantity <= 0:
            raise ValidationError(
                "Shopify line item quantity must be a positive integer."
            )

        variant_id = item.get("variant_id")
        shopify_variant_id = (
            OrderSyncService._shopify_gid(variant_id, "ProductVariant")
            if variant_id not in (None, "")
            else ""
        )

        return {
            "shopify_variant_id": shopify_variant_id,
            "sku_snapshot": str(item.get("sku") or ""),
            "product_title_snapshot": str(
                item.get("title") or item.get("name") or ""
            ),
            "quantity": quantity,
            "unit_price": OrderSyncService._decimal(
                item.get("price"),
                "line item price",
            ),
        }

    @staticmethod
    def _shopify_gid(value, resource):
        if value is None or value == "":
            raise ValidationError(
                f"Shopify {resource.lower()} ID is missing."
            )

        value = str(value).strip()
        if not value:
            raise ValidationError(
                f"Shopify {resource.lower()} ID is missing."
            )

        prefix = f"gid://shopify/{resource}/"
        if value.startswith(prefix):
            if not value[len(prefix):] or "/" in value[len(prefix):]:
                raise ValidationError(
                    f"Shopify {resource.lower()} ID is invalid."
                )
            return value
        if value.isdecimal():
            return f"{prefix}{value}"
        raise ValidationError(
            f"Shopify {resource.lower()} ID is invalid."
        )

    @staticmethod
    def _decimal(value, field_name):
        try:
            amount = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError) as error:
            raise ValidationError(
                f"Shopify {field_name} must be a valid decimal amount."
            ) from error

        if not amount.is_finite():
            raise ValidationError(
                f"Shopify {field_name} must be a finite decimal amount."
            )
        if amount < 0:
            raise ValidationError(
                f"Shopify {field_name} cannot be negative."
            )
        return amount

    @staticmethod
    def _currency(value):
        if (
            not isinstance(value, str)
            or len(value) != 3
            or not value.isascii()
            or not value.isalpha()
        ):
            raise ValidationError("Shopify currency must be a three-letter code.")
        return value.upper()

    @staticmethod
    def _customer_email(shopify_order):
        email = shopify_order.get("email")
        if not email:
            customer = shopify_order.get("customer")
            if isinstance(customer, dict):
                email = customer.get("email")
        if email is None:
            return ""
        if not isinstance(email, str):
            raise ValidationError("Shopify customer email is invalid.")
        return Order._meta.get_field("customer_email").clean(email, None)

# ==================================================
# PUBLIC FUNCTIONS
# ==================================================

def sync_orders():
    service = OrderSyncService()

    return service.sync_orders()
