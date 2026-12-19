import logging

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.inventory.alerts import evaluate_stock_alerts, resolve_alerts_for_deleted_variants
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

                            inventoryPolicy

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

                    inventoryPolicy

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
                            inventoryPolicy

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

    def sync_product(self, shopify_product, *, read_at=None):
        """Validate a GraphQL product and store it. See ``sync_product_data``."""
        return self.sync_product_data(product_from_graphql(shopify_product), read_at=read_at)

    @transaction.atomic
    def sync_product_data(self, data, *, read_at=None):
        """Create or update one product and its variants from validated ProductData.

        Returns counts plus ``skipped_stale`` (data older than what we have),
        ``product_restored`` (it had been soft-deleted) and ``variants_soft_deleted``
        (local variants Shopify no longer lists, now soft-deleted; V2-06).

        ``read_at`` is when the data was read from Shopify. A variant whose stock
        changed locally after that (an inventory webhook processed while we were
        fetching) keeps its newer stock: ours is older.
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
                        "inventory_tracked": variant.inventory_tracked,
                        "inventory_policy": variant.inventory_policy,
                        "is_deleted": False,
                        "deleted_at": None,
                    },
                )
                self._apply_stock(
                    local_variant, variant.inventory_quantity, variant_created, read_at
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

    def _apply_stock(self, variant, quantity, created, read_at):
        """Write Shopify's stock through ``record_stock_change`` unless ours is newer.

        Runs inside ``sync_product_data``'s transaction. The variant row is locked
        first, so an inventory webhook still writing this variant finishes (and its
        movement becomes visible) before we compare.
        """
        locked = ProductVariant.objects.select_for_update().get(pk=variant.pk)
        if (
            not created
            and read_at is not None
            and InventoryMovement.objects.filter(variant=locked, created_at__gte=read_at).exists()
        ):
            logger.info(
                "Keeping newer local stock for variant %s (changed after the product was read)",
                locked.pk,
            )
            variant.inventory_quantity = locked.inventory_quantity
            evaluate_stock_alerts(locked)
            return None
        movement = record_stock_change(
            locked, quantity, source=self.stock_source, webhook_event=self.webhook_event
        )
        variant.inventory_quantity = locked.inventory_quantity
        if movement is None:
            # Stock unchanged, but tracking may have changed: alerts must follow.
            evaluate_stock_alerts(locked)
        return movement

    # --------------------------------------------------
    # SYNC ALL PRODUCTS
    # --------------------------------------------------

    def sync_products(self):
        """Import or refresh the whole catalog.

        One product with data we can't store is logged, counted in
        ``products_failed`` and skipped; it no longer stops the rest of the catalog.
        Shopify API errors still abort (retrying the whole sync is the fix).
        """
        read_at = timezone.now()
        shopify_products = self.product_service.get_products()

        stats = {
            "success": True,
            "products_created": 0,
            "products_updated": 0,
            "products_failed": 0,
            "variants_created": 0,
            "variants_updated": 0,
            "failed_products": [],
        }

        for shopify_product in shopify_products:

            try:
                result = self.sync_product(shopify_product, read_at=read_at)
            except InvalidShopifyProductData as error:
                product_id = (
                    shopify_product.get("id") if isinstance(shopify_product, dict) else None
                )
                stats["products_failed"] += 1
                if len(stats["failed_products"]) < 20:
                    stats["failed_products"].append(
                        {"product": product_id, "error": "; ".join(error.messages)[:200]}
                    )
                logger.warning(
                    "Skipping Shopify product %s in catalog sync: %s", product_id, error
                )
                continue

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
