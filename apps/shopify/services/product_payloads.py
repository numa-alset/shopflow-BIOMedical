"""One validated shape for Shopify product data (V2-05).

Shopify sends products in two formats:

- **GraphQL Admin API** responses (camelCase, GIDs): the full product with all
  variants. This is what we store, via ``product_from_graphql``.
- **Webhook payloads** (REST style, snake_case, numeric IDs). Handlers only
  read the product reference from them (ID and ``updated_at``) via
  ``product_reference_from_webhook``, then fetch the latest full product.

Invalid data raises ``InvalidShopifyProductData``. It is a Django
``ValidationError``, so a webhook event that hits it goes straight to
``dead`` (retrying cannot fix bad data). It is also a ``ValueError``, which
earlier callers of the product sync expect.
"""

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal, InvalidOperation

from django.core.exceptions import ValidationError
from django.utils.dateparse import parse_datetime
from django.utils.text import slugify

from apps.shopify.constants import SHOPIFY_PRODUCT_GID_PREFIX


class InvalidShopifyProductData(ValidationError, ValueError):
    """Shopify product data that cannot be stored."""


@dataclass(frozen=True)
class VariantData:
    shopify_id: str
    title: str
    sku: str
    price: Decimal
    inventory_quantity: int
    inventory_item_id: str | None
    # Shopify only counts stock for tracked items; an untracked item's quantity is
    # meaningless and gets no stock status or alerts.
    inventory_tracked: bool = True
    # DENY: Shopify stops selling at 0. CONTINUE: it keeps selling and stock goes
    # negative (oversold), which is valid Shopify data, not an error.
    inventory_policy: str = "DENY"


@dataclass(frozen=True)
class ProductData:
    shopify_id: str
    title: str
    slug: str
    description: str
    status: str
    updated_at: datetime | None
    variants: list[VariantData] = field(default_factory=list)


@dataclass(frozen=True)
class ProductReference:
    """What a product webhook tells us before we fetch the full product."""

    shopify_id: str
    updated_at: datetime | None


def _parse_timestamp(value, label):
    if value in (None, ""):
        return None
    parsed = parse_datetime(str(value).replace("Z", "+00:00"))
    if parsed is None:
        raise InvalidShopifyProductData(f"Invalid Shopify {label}: {value!r}.")
    return parsed


def _parse_price(value):
    if value is None:
        raise InvalidShopifyProductData("Shopify variant price is missing.")
    try:
        price = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as error:
        raise InvalidShopifyProductData("Invalid Shopify variant price.") from error
    if not price.is_finite() or price < 0:
        raise InvalidShopifyProductData("Shopify variant price must be non-negative.")
    return price


def _parse_quantity(value):
    """Total stock. Negative is allowed: Shopify oversells when the variant's
    inventory policy is CONTINUE (or through POS), and the quantity then drops
    below 0. Rejecting it would send every update of that product to ``dead``."""
    if value is None:
        return 0
    if isinstance(value, bool):
        raise InvalidShopifyProductData("Invalid Shopify inventory quantity.")
    try:
        return int(value)
    except (TypeError, ValueError) as error:
        raise InvalidShopifyProductData("Invalid Shopify inventory quantity.") from error


INVENTORY_POLICIES = ("DENY", "CONTINUE")


def _parse_policy(value):
    policy = str(value or "DENY").upper()
    if policy not in INVENTORY_POLICIES:
        raise InvalidShopifyProductData(f"Unknown Shopify inventory policy: {value!r}.")
    return policy


def variant_from_graphql(node):
    if not isinstance(node, dict) or not node.get("id"):
        raise InvalidShopifyProductData("Shopify variant ID is missing.")
    inventory_item = node.get("inventoryItem") or {}
    return VariantData(
        shopify_id=node["id"],
        title=node.get("title") or "Default",
        sku=node.get("sku") or "",
        price=_parse_price(node.get("price")),
        inventory_quantity=_parse_quantity(node.get("inventoryQuantity")),
        inventory_item_id=inventory_item.get("id") or None,
        # Missing means an older payload/fixture: Shopify tracks inventory by default.
        inventory_tracked=inventory_item.get("tracked") is not False,
        inventory_policy=_parse_policy(node.get("inventoryPolicy")),
    )


def product_from_graphql(node):
    """Validate a GraphQL product (with its ``variants`` list) into ProductData."""
    if not isinstance(node, dict):
        raise InvalidShopifyProductData("Shopify product data must be an object.")
    for key, label in (("id", "ID"), ("title", "title"), ("handle", "handle")):
        if not node.get(key):
            raise InvalidShopifyProductData(f"Shopify product {label} is missing.")

    return ProductData(
        shopify_id=node["id"],
        title=node["title"],
        slug=slugify(node["handle"]),
        description=node.get("descriptionHtml") or "",
        status=node.get("status") or "ACTIVE",
        updated_at=_parse_timestamp(node.get("updatedAt"), "product updatedAt"),
        variants=[variant_from_graphql(variant) for variant in node.get("variants") or []],
    )


def product_reference_from_webhook(payload):
    """Product GID and ``updated_at`` from a products/create or products/update payload."""
    if not isinstance(payload, dict):
        raise InvalidShopifyProductData("Product webhook payload must be an object.")

    shopify_id = payload.get("admin_graphql_api_id")
    if not shopify_id:
        numeric_id = payload.get("id")
        if isinstance(numeric_id, bool) or not str(numeric_id or "").isdecimal():
            raise InvalidShopifyProductData("Product ID is missing from webhook payload.")
        shopify_id = f"{SHOPIFY_PRODUCT_GID_PREFIX}{numeric_id}"

    return ProductReference(
        shopify_id=shopify_id,
        updated_at=_parse_timestamp(payload.get("updated_at"), "webhook updated_at"),
    )
