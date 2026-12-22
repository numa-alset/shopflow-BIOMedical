"""Orders mirror Shopify (V2-22), the same way products do.

- ``orders/create`` and ``orders/updated`` webhooks keep single orders current.
- ``sync_orders`` imports or refreshes every order the app may read: the first
  sync after connecting a shop, the nightly safety net, and "Sync orders now".

Shopify is the only writer: nothing in ShopFlow creates or edits an order.
"""

import logging
from collections import defaultdict
from typing import NamedTuple

from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Subquery
from django.utils import timezone

from apps.orders.models import Order, OrderItem
from apps.products.models import ProductVariant
from apps.shopify.client import ShopifyAPIError, ShopifyClient, ShopifyPermanentError
from apps.shopify.services.order_payloads import order_from_graphql

logger = logging.getLogger(__name__)

# ==================================================
# GRAPHQL QUERIES
# ==================================================

ORDERS_PER_PAGE = 25
LINE_ITEMS_PER_PAGE = 50

LINE_ITEM_FIELDS = """
    nodes {
        id
        title
        sku
        quantity
        originalUnitPriceSet { shopMoney { amount } }
        variant { id }
    }
    pageInfo { hasNextPage endCursor }
"""

# Newest first: if a very long first import is cut off, the recent orders are in.
ORDERS_QUERY = (
    """
query GetOrders($first: Int!, $after: String, $lineItems: Int!, $withEmail: Boolean!) {
    orders(first: $first, after: $after, sortKey: CREATED_AT, reverse: true) {
        nodes {
            id
            name
            email @include(if: $withEmail)
            createdAt
            updatedAt
            cancelledAt
            currencyCode
            displayFinancialStatus
            displayFulfillmentStatus
            totalPriceSet { shopMoney { amount } }
            lineItems(first: $lineItems) {"""
    + LINE_ITEM_FIELDS
    + """}
        }
        pageInfo { hasNextPage endCursor }
    }
}
"""
)

ORDER_LINE_ITEMS_QUERY = (
    """
query GetOrderLineItems($id: ID!, $first: Int!, $after: String) {
    order(id: $id) {
        lineItems(first: $first, after: $after) {"""
    + LINE_ITEM_FIELDS
    + """}
    }
}
"""
)


# ==================================================
# SHOPIFY ORDER RETRIEVAL
# ==================================================


def _next_cursor(connection, what):
    """Cursor of the next page, or None on the last one."""
    page_info = connection.get("pageInfo") or {}
    if not page_info.get("hasNextPage"):
        return None
    if not page_info.get("endCursor"):
        raise ShopifyAPIError(f"{what} pagination returned no cursor.")
    return page_info["endCursor"]


def _is_email_denied(error):
    """Customer e-mail is protected data: Shopify answers "This app is not approved
    to use the email field" until the app is granted it."""
    message = str(error).lower()
    return "not approved" in message and "email" in message


class ShopifyOrderService:

    def __init__(self, client=None, shop=None):
        self.client = client or ShopifyClient(shop=shop)
        self._with_email = True

    def iter_order_pages(self):
        """Yield lists of GraphQL orders, ``lineItems`` flattened to a complete list.

        Without the ``read_all_orders`` scope Shopify only returns orders from the
        last 60 days.
        """
        cursor = None
        while True:
            connection = self._fetch_page(cursor).get("orders")
            if not isinstance(connection, dict) or not isinstance(connection.get("nodes"), list):
                raise ShopifyAPIError("Invalid Shopify orders response.")
            yield [
                {**order, "lineItems": self._all_line_items(order)}
                for order in connection["nodes"]
            ]
            cursor = _next_cursor(connection, "Order")
            if cursor is None:
                return

    def _fetch_page(self, cursor):
        variables = {
            "first": ORDERS_PER_PAGE,
            "after": cursor,
            "lineItems": LINE_ITEMS_PER_PAGE,
            "withEmail": self._with_email,
        }
        try:
            return self.client.graphql(ORDERS_QUERY, variables)
        except ShopifyPermanentError as error:
            if not self._with_email or not _is_email_denied(error):
                raise
            logger.warning(
                "The app may not read customer e-mails (protected customer data); "
                "syncing orders without them."
            )
            self._with_email = False
            return self.client.graphql(ORDERS_QUERY, {**variables, "withEmail": False})

    def _all_line_items(self, order):
        connection = order.get("lineItems") or {}
        line_items = list(connection.get("nodes") or [])
        while cursor := _next_cursor(connection, "Line item"):
            data = self.client.graphql(
                ORDER_LINE_ITEMS_QUERY, {"id": order["id"], "first": 100, "after": cursor}
            )
            if not data.get("order"):
                raise ShopifyAPIError(f"Order {order['id']} was not found.")
            connection = data["order"].get("lineItems") or {}
            line_items.extend(connection.get("nodes") or [])
        return line_items


# ==================================================
# ORDER SYNCHRONIZATION
# ==================================================


class OrderSyncResult(NamedTuple):
    order: Order
    action: str  # created | updated | skipped_stale | skipped_deleted


class OrderSyncService:

    def __init__(self, shop, order_service=None):
        if shop is None:
            raise ValueError("OrderSyncService requires a shop.")
        self.shop = shop
        self._order_service = order_service

    @property
    def order_service(self):
        # Created on first use: storing a webhook's order needs no API client.
        if self._order_service is None:
            self._order_service = ShopifyOrderService(shop=self.shop)
        return self._order_service

    # --------------------------------------------------
    # SYNC ONE ORDER
    # --------------------------------------------------

    @transaction.atomic
    def sync_order_data(self, data, *, read_at=None):
        """Create or update one order and its line items from validated OrderData.

        Data older than what we stored is skipped. ``read_at`` is when the order was
        read from the API: only a read made after the deletion proves that a deleted
        order still exists, so a late webhook never brings one back.
        """
        fields = {
            "name": data.name,
            "currency": data.currency,
            "total": data.total,
            "status": data.status,
            "financial_status": data.financial_status,
            "fulfillment_status": data.fulfillment_status,
            "cancelled_at": data.cancelled_at,
        }
        if data.created_at:
            fields["shopify_created_at"] = data.created_at
        if data.updated_at:
            fields["shopify_updated_at"] = data.updated_at
        if data.customer_email is not None:
            fields["customer_email"] = data.customer_email

        # Locks an existing row, so concurrent syncs of one order run one at a time.
        order, created = Order.objects.select_for_update().get_or_create(
            shop=self.shop, shopify_order_id=data.shopify_id, defaults=fields
        )
        if not created:
            if order.is_deleted and not (read_at and read_at > order.deleted_at):
                return OrderSyncResult(order, "skipped_deleted")
            if (
                data.updated_at
                and order.shopify_updated_at
                and data.updated_at < order.shopify_updated_at
            ):
                logger.info(
                    "Skipping stale Shopify order data: order=%s incoming=%s stored=%s",
                    data.shopify_id,
                    data.updated_at,
                    order.shopify_updated_at,
                )
                return OrderSyncResult(order, "skipped_stale")
            if order.customer_anonymized_at:
                fields.pop("customer_email", None)  # erased for GDPR (V2-29): stays erased
            for name, value in {**fields, "is_deleted": False, "deleted_at": None}.items():
                setattr(order, name, value)
            order.save()

        self._sync_line_items(order, data.line_items)
        return OrderSyncResult(order, "created" if created else "updated")

    def _sync_line_items(self, order, line_items):
        """Make the order's items match Shopify's.

        SKU, title and price are snapshots from the time of the order: they are
        written once. Quantity and a missing variant link are kept current.
        """
        variants = self._variants(order, line_items)
        existing, without_id = {}, defaultdict(list)
        for item in order.items.order_by("pk"):
            if item.shopify_line_item_id:
                existing[item.shopify_line_item_id] = item
            else:  # stored before V2-22: recognised by its variant
                without_id[item.shopify_variant_id].append(item)

        kept = []
        for line in line_items:
            item = existing.pop(line.shopify_id, None)
            if item is None and without_id[line.shopify_variant_id]:
                item = without_id[line.shopify_variant_id].pop(0)
            variant = variants.get(line.shopify_variant_id)
            if item is None:
                item = OrderItem(
                    order=order,
                    shopify_variant_id=line.shopify_variant_id,
                    sku_snapshot=line.sku,
                    product_title_snapshot=line.title,
                    unit_price=line.unit_price,
                )
            item.shopify_line_item_id = line.shopify_id
            item.quantity = line.quantity
            item.variant = item.variant or variant
            item.save()
            kept.append(item.pk)
        order.items.exclude(pk__in=kept).delete()

    def _variants(self, order, line_items):
        variant_ids = {line.shopify_variant_id for line in line_items} - {""}
        variants = {
            variant.shopify_variant_id: variant
            for variant in ProductVariant.objects.filter(
                shop=self.shop, shopify_variant_id__in=variant_ids
            )
        }
        for variant_id in sorted(variant_ids - variants.keys()):
            logger.warning(
                "No local product variant matches Shopify order: order_id=%s variant_id=%s",
                order.shopify_order_id,
                variant_id,
            )
        return variants

    # --------------------------------------------------
    # SYNC ALL ORDERS
    # --------------------------------------------------

    def sync_orders(self):
        """Import or refresh every order Shopify returns, page by page.

        One order with data we can't store is logged, counted in ``orders_failed``
        and skipped. Shopify API errors abort; pages already stored are kept.
        """
        stats = {
            "success": True,
            "orders_created": 0,
            "orders_updated": 0,
            "orders_skipped": 0,
            "orders_failed": 0,
            "failed_orders": [],
        }
        read_at = timezone.now()
        for orders in self.order_service.iter_order_pages():
            for node in orders:
                try:
                    result = self.sync_order_data(order_from_graphql(node), read_at=read_at)
                except ValidationError as error:
                    order_id = node.get("id") if isinstance(node, dict) else None
                    stats["orders_failed"] += 1
                    if len(stats["failed_orders"]) < 20:
                        stats["failed_orders"].append(
                            {"order": order_id, "error": "; ".join(error.messages)[:200]}
                        )
                    logger.warning(
                        "Skipping Shopify order %s in order sync: %s", order_id, error
                    )
                    continue
                key = "skipped" if result.action.startswith("skipped") else result.action
                stats[f"orders_{key}"] += 1
            read_at = timezone.now()  # the next page is read after this point
        return stats


@transaction.atomic
def soft_delete_order(shop, shopify_order_id):
    """``orders/delete``: hide the order. The row stays, like a deleted product's.

    Returns ``action`` = ``deleted`` | ``already_deleted`` | ``not_found``.
    """
    order = (
        Order.objects.select_for_update()
        .filter(shop=shop, shopify_order_id=shopify_order_id)
        .first()
    )
    if order is None:
        action = "not_found"
    elif order.is_deleted:
        action = "already_deleted"
    else:
        order.is_deleted = True
        order.deleted_at = timezone.now()
        order.save(update_fields=["is_deleted", "deleted_at", "updated_at"])
        action = "deleted"
    logger.info("orders/delete for %s: %s", shopify_order_id, action)
    return {"action": action, "order": shopify_order_id}


# ==================================================
# PUBLIC FUNCTIONS
# ==================================================


def link_order_items(shop):
    """Link items whose variant was not in the catalog yet when the order arrived.

    Runs after every catalog sync, so orders and products may be imported in any
    order. Returns the number of items linked.
    """
    variant = ProductVariant.objects.filter(
        shop=shop, shopify_variant_id=OuterRef("shopify_variant_id")
    )
    return (
        OrderItem.objects.filter(order__shop=shop, variant__isnull=True)
        .exclude(shopify_variant_id="")
        .filter(Exists(variant))
        .update(variant=Subquery(variant.values("pk")[:1]))
    )


def sync_orders(shop):
    return OrderSyncService(shop=shop).sync_orders()


def run_manual_order_sync(shop, *, actor=None):
    """A full order sync started by a person (command, dashboard), audited (V2-20).

    The audit entry is written whether the sync succeeds or fails; a failure is
    re-raised afterwards.
    """
    from apps.audit import services as audit
    from apps.common.redaction import redact

    try:
        stats = sync_orders(shop=shop)
    except Exception as error:
        audit.record(
            audit.Action.ORDER_SYNC,
            actor=actor,
            shop=shop,
            entity=shop,
            after={"succeeded": False, "error": redact(error)[:500]},
        )
        raise
    audit.record(
        audit.Action.ORDER_SYNC,
        actor=actor,
        shop=shop,
        entity=shop,
        after={"succeeded": True, **stats},
    )
    return stats
