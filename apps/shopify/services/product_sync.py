import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.inventory.alerts import resolve_alerts_for_deleted_variants
from apps.inventory.models import InventoryMovement
from apps.inventory.services import record_stock_change
from apps.products.models import Product, ProductVariant
from apps.shopify.client import ShopifyAPIError, ShopifyClient
from apps.shopify.services.product_payloads import (
    InvalidShopifyProductData,
    product_from_graphql,
)

logger = logging.getLogger(__name__)

# ==================================================
# GRAPHQL QUERIES
# ==================================================

PRODUCTS_QUERY = """
query GetProducts($first: Int!, $after: String) {

    products(first: $first, after: $after) {

        edges {

            node {

                id
                title
                handle
                descriptionHtml

                vendor
                productType
                status

                createdAt
                updatedAt

                variants(first: 100) {

                    edges {

                        node {

                            id
                            title
                            sku
                            price

                            inventoryQuantity

                            inventoryItem {
                                id
                                tracked
                            }

                        }
                    }

                    pageInfo {
                        hasNextPage
                        endCursor
                    }

                }

            }
        }

        pageInfo {
            hasNextPage
            endCursor
        }

    }
}
"""


PRODUCT_VARIANTS_QUERY = """
query GetProductVariants(
    $productId: ID!,
    $first: Int!,
    $after: String
) {

    product(id: $productId) {

        variants(first: $first, after: $after) {

            edges {

                node {

                    id
                    title
                    sku
                    price

                    inventoryQuantity

                    inventoryItem {
                        id
                        tracked
                    }

                }
            }

            pageInfo {
                hasNextPage
                endCursor
            }

        }
    }
}
"""


# ==================================================
# SHOPIFY PRODUCT RETRIEVAL
# ==================================================

class ShopifyProductService:

    def __init__(self, client=None, shop=None):

        self.client = client or ShopifyClient(shop=shop)

    def _get_all_variants(self, product):

        connection = product.get("variants", {})

        variants = [
            edge["node"]
            for edge in connection.get("edges", [])
        ]

        page_info = connection.get("pageInfo", {})

        while page_info.get("hasNextPage"):

            cursor = page_info.get("endCursor")

            if not cursor:
                raise ShopifyAPIError(
                    "Variant pagination returned no cursor."
                )

            data = self.client.graphql(
                PRODUCT_VARIANTS_QUERY,
                {
                    "productId": product["id"],
                    "first": 100,
                    "after": cursor,
                },
            )

            product_data = data.get("product")

            if not product_data:
                raise ShopifyAPIError(
                    f"Product {product['id']} was not found."
                )

            connection = product_data.get("variants", {})

            variants.extend(
                edge["node"]
                for edge in connection.get("edges", [])
            )

            page_info = connection.get("pageInfo", {})

        return variants

    def get_products(self):

        products = []

        cursor = None

        while True:

            data = self.client.graphql(
                PRODUCTS_QUERY,
                {
                    "first": 50,
                    "after": cursor,
                },
            )

            connection = data.get("products")

            if not isinstance(connection, dict):
                raise ShopifyAPIError(
                    "Invalid Shopify products response."
                )

            for edge in connection.get("edges", []):

                product = edge["node"]

                product["variants"] = self._get_all_variants(
                    product
                )

                products.append(product)

            page_info = connection.get("pageInfo", {})

            if not page_info.get("hasNextPage"):
                break

            cursor = page_info.get("endCursor")

            if not cursor:
                raise ShopifyAPIError(
                    "Product pagination returned no cursor."
                )

        return products

    def get_product(self, product_id):

        query = """
        query GetProduct($id: ID!) {

            product(id: $id) {

                id
                title
                handle
                descriptionHtml
                status
                updatedAt

                variants(first: 100) {

                    edges {

                        node {
                            id
                            title
                            sku
                            price
                            inventoryQuantity

                            inventoryItem {
                                id
                                tracked
                            }
                        }
                    }

                    pageInfo {
                        hasNextPage
                        endCursor
                    }
                }
            }
        }
        """

        data = self.client.graphql(
            query,
            {"id": product_id},
        )

        product = data.get("product")

        if product:
            product["variants"] = self._get_all_variants(
                product
            )

        return product


# ==================================================
# PRODUCT SYNCHRONIZATION
# ==================================================

class ProductSyncService:

    def __init__(
        self,
        product_service=None,
        shop=None,
        *,
        stock_source=InventoryMovement.Source.SYNC,
        webhook_event=None,
    ):

        self.shop = shop
        self._product_service = product_service
        # Recorded on every stock change this sync makes (V2-10).
        self.stock_source = stock_source
        self.webhook_event = webhook_event

    @property
    def product_service(self):
        # Created on first use: syncing a product we already have needs no API client.
        if self._product_service is None:
            self._product_service = ShopifyProductService(shop=self.shop)
        return self._product_service

    # --------------------------------------------------
    # SYNC ONE PRODUCT
    # --------------------------------------------------

    def sync_product(self, shopify_product):
        """Validate a GraphQL product and store it. See ``sync_product_data``."""
        return self.sync_product_data(product_from_graphql(shopify_product))

    @transaction.atomic
    def sync_product_data(self, data):
        """Create or update one product and its variants from validated ProductData.

        Returns counts plus ``skipped_stale`` (data older than what we have),
        ``product_restored`` (it had been soft-deleted) and ``variants_soft_deleted``
        (local variants Shopify no longer lists, now soft-deleted; V2-06).
        """
        # Lock the existing row so concurrent syncs of one product run one at a time,
        # then refuse data older than what we already applied.
        existing = (
            Product.objects.select_for_update()
            .filter(shop=self.shop, shopify_product_id=data.shopify_id)
            .only("pk", "shopify_updated_at", "is_deleted")
            .first()
        )
        if (
            existing
            and data.updated_at
            and existing.shopify_updated_at
            and data.updated_at < existing.shopify_updated_at
        ):
            logger.info(
                "Skipping stale Shopify product data: product=%s incoming=%s stored=%s",
                data.shopify_id,
                data.updated_at,
                existing.shopify_updated_at,
            )
            return {
                "product_created": False,
                "product_restored": False,
                "variants_created": 0,
                "variants_updated": 0,
                "variants_soft_deleted": 0,
                "skipped_stale": True,
            }

        product_defaults = {
            "name": data.title,
            "slug": data.slug,
            "description": data.description,
            "status": data.status,
            "shop": self.shop,
            # Showing up in Shopify again restores a soft-deleted product.
            "is_deleted": False,
            "deleted_at": None,
        }
        if data.updated_at:
            product_defaults["shopify_updated_at"] = data.updated_at

        try:
            product, product_created = Product.objects.update_or_create(
                shopify_product_id=data.shopify_id,
                shop=self.shop,
                defaults=product_defaults,
            )

            variants_created = 0
            variants_updated = 0

            for variant in data.variants:
                # Stock is not set here: record_stock_change sets it and writes
                # the movement (a new variant starts at 0, so its first sync is
                # recorded as 0 → n).
                local_variant, variant_created = ProductVariant.objects.update_or_create(
                    shopify_variant_id=variant.shopify_id,
                    shop=self.shop,
                    defaults={
                        "product": product,
                        "shop": self.shop,
                        "title": variant.title,
                        "sku": variant.sku,
                        "price": variant.price,
                        "shopify_inventory_item_id": variant.inventory_item_id,
                        "is_deleted": False,
                        "deleted_at": None,
                    },
                )
                record_stock_change(
                    local_variant,
                    variant.inventory_quantity,
                    source=self.stock_source,
                    webhook_event=self.webhook_event,
                )
                if variant_created:
                    variants_created += 1
                else:
                    variants_updated += 1

        except IntegrityError as error:
            # Local conflict (duplicate slug or inventory item); retrying won't fix it.
            raise InvalidShopifyProductData(
                "Database integrity error while synchronizing "
                f"Shopify product {data.shopify_id}. "
                "Check duplicate slugs or inventory item IDs."
            ) from error

        # Variants Shopify no longer lists: soft-delete (order lines may reference them).
        dropped = (
            product.variants.alive()
            .exclude(shopify_variant_id__in=[variant.shopify_id for variant in data.variants])
            .exclude(shopify_variant_id__isnull=True)
        )
        dropped_ids = list(dropped.values_list("shopify_variant_id", flat=True))
        variants_soft_deleted = 0
        if dropped_ids:
            now = timezone.now()
            dropped_pks = list(dropped.values_list("pk", flat=True))
            variants_soft_deleted = dropped.update(
                is_deleted=True, deleted_at=now, updated_at=now
            )
            resolve_alerts_for_deleted_variants(dropped_pks, now=now)
            logger.info(
                "Soft-deleted %s variant(s) of %s that Shopify no longer lists: %s",
                variants_soft_deleted,
                data.shopify_id,
                dropped_ids,
            )

        return {
            "product_created": product_created,
            "variants_created": variants_created,
            "variants_updated": variants_updated,
            "variants_soft_deleted": variants_soft_deleted,
            "product_restored": bool(existing and existing.is_deleted),
            "skipped_stale": False,
        }

    # --------------------------------------------------
    # SYNC ALL PRODUCTS
    # --------------------------------------------------

    def sync_products(self):

        shopify_products = self.product_service.get_products()

        stats = {
            "success": True,
            "products_created": 0,
            "products_updated": 0,
            "variants_created": 0,
            "variants_updated": 0,
        }

        for shopify_product in shopify_products:

            result = self.sync_product(shopify_product)

            if result["product_created"]:
                stats["products_created"] += 1
            else:
                stats["products_updated"] += 1

            stats["variants_created"] += (
                result["variants_created"]
            )

            stats["variants_updated"] += (
                result["variants_updated"]
            )

        return stats


# ==================================================
# PUBLIC FUNCTIONS
# ==================================================

def get_shopify_products(shop=None):

    service = ShopifyProductService(shop=shop)

    return service.get_products()


def get_shopify_product(product_id, shop=None):

    service = ShopifyProductService(shop=shop)

    return service.get_product(product_id)


def sync_products(shop=None, **options):

    service = ProductSyncService(shop=shop, **options)

    return service.sync_products()


def run_manual_sync(shop, *, actor=None):
    """A full catalog sync started by a person (command, later the API), audited (V2-20).

    The audit entry is written whether the sync succeeds or fails; a failure is
    re-raised afterwards.
    """
    from apps.audit import services as audit
    from apps.common.redaction import redact

    try:
        stats = sync_products(shop=shop)
    except Exception as error:
        audit.record(
            audit.Action.CATALOG_SYNC,
            actor=actor,
            shop=shop,
            entity=shop,
            after={"succeeded": False, "error": redact(error)[:500]},
        )
        raise
    audit.record(
        audit.Action.CATALOG_SYNC,
        actor=actor,
        shop=shop,
        entity=shop,
        after={"succeeded": True, **stats},
    )
    return stats


def sync_product(shopify_product, shop=None):

    service = ProductSyncService(shop=shop)

    return service.sync_product(shopify_product)
