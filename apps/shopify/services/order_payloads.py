"""One validated shape for Shopify order data (V2-22), like ``product_payloads``.

Shopify sends orders in two formats and both are stored through ``OrderData``:

- **Webhook payloads** (REST style, snake_case, numeric IDs): the complete order,
  so ``orders/create`` and ``orders/updated`` need no API call. This also covers
  orders older than 60 days, which the API hides without ``read_all_orders``.
- **GraphQL Admin API** nodes (camelCase, GIDs): the full order sync.

Invalid data raises ``InvalidShopifyOrderData``, a ``ValidationError``: a webhook
event goes straight to ``dead`` and the full sync skips that one order.
"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_naive

from apps.orders.models import Order, OrderItem

SKU_MAX_LENGTH = OrderItem._meta.get_field("sku_snapshot").max_length
TITLE_MAX_LENGTH = OrderItem._meta.get_field("product_title_snapshot").max_length

# REST and GraphQL name the same fulfillment states differently. "restocked" and
# "open" are Shopify's old names for unfulfilled.
FULFILLMENT_ALIASES = {
    "": "unfulfilled",
    "open": "unfulfilled",
    "restocked": "unfulfilled",
    "partial": "partially_fulfilled",
    "pending_fulfillment": "in_progress",
}
PAID_STATES = frozenset({"paid", "partially_refunded"})
PAYMENT_STARTED_STATES = PAID_STATES | {"authorized", "partially_paid"}
NOTHING_TO_SHIP_STATES = frozenset({"fulfilled", "fulfillment_not_required"})


class InvalidShopifyOrderData(ValidationError):
    """Shopify order data that cannot be stored."""


@dataclass(frozen=True)
class LineItemData:
    shopify_id: str
    shopify_variant_id: str  # "" for custom items and variants deleted in Shopify
    sku: str
    title: str
    quantity: int
    unit_price: Decimal


@dataclass(frozen=True)
class OrderData:
    shopify_id: str
    name: str
    customer_email: str | None  # None: Shopify did not let us read it
    currency: str
    total: Decimal
    financial_status: str
    fulfillment_status: str
    cancelled_at: datetime | None
    created_at: datetime | None
    updated_at: datetime | None
    line_items: list[LineItemData] = field(default_factory=list)

    @property
    def status(self):
        """Our order status, derived from Shopify's payment and fulfillment states."""
        if self.cancelled_at:
            return Order.Status.CANCELLED
        if self.financial_status == "refunded":
            return Order.Status.COMPLETED
        if self.fulfillment_status in NOTHING_TO_SHIP_STATES:
            if self.financial_status in PAID_STATES:
                return Order.Status.COMPLETED
            if self.fulfillment_status == "fulfilled":
                return Order.Status.SHIPPED
        if self.financial_status in PAYMENT_STARTED_STATES:
            return Order.Status.CONFIRMED
        return Order.Status.PENDING


# --------------------------------------------------
# Shopify formats
# --------------------------------------------------


def order_from_webhook(payload):
    """Validate an orders/create or orders/updated payload into OrderData."""
    if not isinstance(payload, dict):
        raise InvalidShopifyOrderData("Shopify order payload must be an object.")
    line_items = payload.get("line_items")
    if not isinstance(line_items, list):
        raise InvalidShopifyOrderData("Shopify order payload must contain a line_items list.")

    email = payload.get("email")
    if not email and isinstance(payload.get("customer"), dict):
        email = payload["customer"].get("email")

    return OrderData(
        shopify_id=order_id_from_webhook(payload),
        name=_text(payload.get("name"), 50),
        customer_email=_email(email),
        currency=_currency(payload.get("currency", "EUR")),
        total=_amount(payload.get("total_price"), "total_price"),
        financial_status=_state(payload.get("financial_status")),
        fulfillment_status=_fulfillment(payload.get("fulfillment_status")),
        cancelled_at=_timestamp(payload.get("cancelled_at"), "cancelled_at"),
        created_at=_timestamp(payload.get("created_at"), "created_at"),
        updated_at=_timestamp(payload.get("updated_at"), "updated_at"),
        line_items=[_line_item_from_webhook(item) for item in line_items],
    )


def order_id_from_webhook(payload):
    """Order GID from any orders/* payload (orders/delete carries only the ID)."""
    if not isinstance(payload, dict):
        raise InvalidShopifyOrderData("Shopify order payload must be an object.")
    return _gid(payload.get("admin_graphql_api_id") or payload.get("id"), "Order")


def _line_item_from_webhook(item):
    if not isinstance(item, dict):
        raise InvalidShopifyOrderData("Each Shopify line item must be an object.")
    return _line_item(
        shopify_id=item.get("admin_graphql_api_id") or item.get("id"),
        variant_id=item.get("variant_id"),
        sku=item.get("sku"),
        title=item.get("title") or item.get("name"),
        quantity=item.get("quantity"),
        unit_price=item.get("price"),
    )


def order_from_graphql(node):
    """Validate a GraphQL order (with its ``lineItems`` as a list) into OrderData."""
    if not isinstance(node, dict):
        raise InvalidShopifyOrderData("Shopify order data must be an object.")
    line_items = node.get("lineItems")
    if not isinstance(line_items, list):
        raise InvalidShopifyOrderData("Shopify order data has no line items list.")

    return OrderData(
        shopify_id=_gid(node.get("id"), "Order"),
        name=_text(node.get("name"), 50),
        customer_email=_email(node["email"]) if "email" in node else None,
        currency=_currency(node.get("currencyCode")),
        total=_amount(_shop_money(node.get("totalPriceSet")), "order total"),
        financial_status=_state(node.get("displayFinancialStatus")),
        fulfillment_status=_fulfillment(node.get("displayFulfillmentStatus")),
        cancelled_at=_timestamp(node.get("cancelledAt"), "cancelledAt"),
        created_at=_timestamp(node.get("createdAt"), "createdAt"),
        updated_at=_timestamp(node.get("updatedAt"), "updatedAt"),
        line_items=[_line_item_from_graphql(item) for item in line_items],
    )


def _line_item_from_graphql(item):
    if not isinstance(item, dict):
        raise InvalidShopifyOrderData("Each Shopify line item must be an object.")
    return _line_item(
        shopify_id=item.get("id"),
        variant_id=(item.get("variant") or {}).get("id"),
        sku=item.get("sku"),
        title=item.get("title"),
        quantity=item.get("quantity"),
        unit_price=_shop_money(item.get("originalUnitPriceSet")),
    )


# --------------------------------------------------
# Values
# --------------------------------------------------


def _line_item(*, shopify_id, variant_id, sku, title, quantity, unit_price):
    return LineItemData(
        shopify_id=_gid(shopify_id, "LineItem") if shopify_id else "",
        shopify_variant_id=_gid(variant_id, "ProductVariant") if variant_id else "",
        sku=_text(sku, SKU_MAX_LENGTH),
        title=_text(title, TITLE_MAX_LENGTH),
        quantity=_quantity(quantity),
        unit_price=_amount(unit_price, "line item price"),
    )


def _gid(value, resource):
    value = "" if value is None else str(value).strip()
    if not value:
        raise InvalidShopifyOrderData(f"Shopify {resource} ID is missing.")
    prefix = f"gid://shopify/{resource}/"
    number = value.removeprefix(prefix)
    if not number.isdecimal():
        raise InvalidShopifyOrderData(f"Shopify {resource} ID is invalid.")
    return f"{prefix}{number}"


def _text(value, max_length):
    return str(value or "")[:max_length]


def _state(value):
    return str(value or "").lower()


def _fulfillment(value):
    state = _state(value)
    return FULFILLMENT_ALIASES.get(state, state)


def _shop_money(money_bag):
    return ((money_bag or {}).get("shopMoney") or {}).get("amount")


def _amount(value, label):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise InvalidShopifyOrderData(
            f"Shopify {label} must be a valid decimal amount."
        ) from error
    if not amount.is_finite():
        raise InvalidShopifyOrderData(f"Shopify {label} must be a finite decimal amount.")
    if amount < 0:
        raise InvalidShopifyOrderData(f"Shopify {label} cannot be negative.")
    return amount


def _quantity(value):
    is_number = isinstance(value, int) and not isinstance(value, bool)
    if not is_number and not (isinstance(value, str) and value.isdecimal()):
        raise InvalidShopifyOrderData("Shopify line item quantity must be a positive integer.")
    if int(value) <= 0:
        raise InvalidShopifyOrderData("Shopify line item quantity must be a positive integer.")
    return int(value)


def _currency(value):
    if not isinstance(value, str) or len(value) != 3 or not (value.isascii() and value.isalpha()):
        raise InvalidShopifyOrderData("Shopify currency must be a three-letter code.")
    return value.upper()


def _email(value):
    if not value:
        return ""
    if not isinstance(value, str):
        raise InvalidShopifyOrderData("Shopify customer email is invalid.")
    return Order._meta.get_field("customer_email").clean(value, None)


def _timestamp(value, label):
    if value in (None, ""):
        return None
    try:
        parsed = parse_datetime(str(value))
    except ValueError:
        parsed = None
    if parsed is None or is_naive(parsed):
        raise InvalidShopifyOrderData(f"Invalid Shopify order {label}: {value!r}.")
    return parsed
