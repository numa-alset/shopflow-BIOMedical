"""Product deletion with soft delete and restore (V2-06)."""

from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.orders.models import Order, OrderItem
from apps.products.models import Product, ProductVariant
from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shopify.services.product_deletion import soft_delete_product
from apps.shopify.webhooks.handlers import handle_product_delete, handle_product_update
from apps.shops.models import Shop, ShopMembership

FETCH = "apps.shopify.webhooks.handlers.get_shopify_product"
GID = "gid://shopify/Product/42"


def graphql_product(updated_at="2026-12-03T09:00:00Z", handle="zelt", variant_ids=(1, 2)):
    return {
        "id": GID,
        "title": "Zelt",
        "handle": handle,
        "status": "ACTIVE",
        "updatedAt": updated_at,
        "variants": [
            {"id": f"gid://shopify/ProductVariant/{n}", "price": "10", "sku": f"Z-{n}"}
            for n in variant_ids
        ],
    }


class CatalogMixin:
    def make_catalog(self):
        self.shop = Shop.objects.create(name="Shop", domain="delete.myshopify.com")
        self.product = Product.objects.create(
            shop=self.shop, shopify_product_id=GID, name="Zelt", slug="zelt"
        )
        self.variants = [
            ProductVariant.objects.create(
                shop=self.shop,
                product=self.product,
                shopify_variant_id=f"gid://shopify/ProductVariant/{n}",
                title=f"V{n}",
                sku=f"Z-{n}",
                price="10",
                inventory_quantity=3,
                minimum_stock=5,
            )
            for n in (1, 2)
        ]

    def event(self, topic, payload):
        self._counter = getattr(self, "_counter", 0) + 1
        return ShopifyWebhookEvent.objects.create(
            shop=self.shop,
            webhook_id=f"wh-{self._counter}",
            topic=topic,
            shop_domain=self.shop.domain,
            payload=payload,
        )


class SoftDeleteTests(CatalogMixin, TestCase):
    def setUp(self):
        self.make_catalog()

    def test_delete_soft_deletes_product_and_variants(self):
        result = handle_product_delete(self.event("products/delete", {"id": 42}))

        self.assertEqual(result["action"], "deleted")
        self.assertEqual(result["variants_deleted"], 2)
        self.product.refresh_from_db()
        self.assertTrue(self.product.is_deleted)
        self.assertIsNotNone(self.product.deleted_at)
        for variant in self.variants:
            variant.refresh_from_db()
            self.assertTrue(variant.is_deleted)
            self.assertEqual(variant.deleted_at, self.product.deleted_at)
        # Rows stay: order history and restore depend on them.
        self.assertEqual(Product.objects.count(), 1)
        self.assertEqual(ProductVariant.objects.count(), 2)

    def test_delete_frees_the_handle_for_a_new_product(self):
        handle_product_delete(self.event("products/delete", {"id": 42}))

        self.product.refresh_from_db()
        self.assertNotEqual(self.product.slug, "zelt")
        # Shopify lets a new product reuse the deleted product's handle.
        Product.objects.create(
            shop=self.shop, shopify_product_id="gid://shopify/Product/99", name="Z2", slug="zelt"
        )

    def test_duplicate_delete_changes_nothing(self):
        handle_product_delete(self.event("products/delete", {"id": 42}))
        self.product.refresh_from_db()
        first_deleted_at = self.product.deleted_at

        result = handle_product_delete(self.event("products/delete", {"id": 42}))

        self.assertEqual(result["action"], "already_deleted")
        self.product.refresh_from_db()
        self.assertEqual(self.product.deleted_at, first_deleted_at)

    def test_delete_of_an_unknown_product_is_skipped(self):
        result = handle_product_delete(self.event("products/delete", {"id": 777}))

        self.assertEqual(result["action"], "not_found")
        self.product.refresh_from_db()
        self.assertFalse(self.product.is_deleted)  # other products are untouched

    def test_order_history_survives_deletion(self):
        order = Order.objects.create(shop=self.shop, shopify_order_id="o-1", total="10")
        item = OrderItem.objects.create(
            order=order,
            variant=self.variants[0],
            quantity=1,
            unit_price="10",
            sku_snapshot="Z-1",
            product_title_snapshot="Zelt",
        )

        soft_delete_product(self.shop, GID)

        item.refresh_from_db()
        self.assertEqual(item.variant_id, self.variants[0].pk)
        self.assertEqual(item.product_title_snapshot, "Zelt")

    def test_queryset_helpers(self):
        soft_delete_product(self.shop, GID)

        self.assertEqual(Product.objects.alive().count(), 0)
        self.assertEqual(Product.objects.deleted().count(), 1)
        self.assertEqual(ProductVariant.objects.alive().count(), 0)


class RestoreTests(CatalogMixin, TestCase):
    def setUp(self):
        self.make_catalog()
        soft_delete_product(self.shop, GID)

    @patch(FETCH)
    def test_update_for_a_deleted_product_restores_it(self, fetch):
        fetch.return_value = graphql_product(variant_ids=(1,))

        result = handle_product_update(
            self.event("products/update", {"id": 42, "updated_at": "2026-12-03T09:00:00Z"})
        )

        self.assertTrue(result["product_restored"])
        self.product.refresh_from_db()
        self.assertFalse(self.product.is_deleted)
        self.assertIsNone(self.product.deleted_at)
        self.assertEqual(self.product.slug, "zelt")
        restored, still_gone = (ProductVariant.objects.get(pk=v.pk) for v in self.variants)
        self.assertFalse(restored.is_deleted)
        self.assertTrue(still_gone.is_deleted)  # Shopify doesn't list it any more


class VariantDroppedInShopifyTests(CatalogMixin, TestCase):
    def setUp(self):
        self.make_catalog()

    @patch(FETCH)
    def test_variant_shopify_no_longer_lists_is_soft_deleted(self, fetch):
        fetch.return_value = graphql_product(variant_ids=(1,))

        result = handle_product_update(
            self.event("products/update", {"id": 42, "updated_at": "2026-12-03T09:00:00Z"})
        )

        self.assertEqual(result["variants_soft_deleted"], 1)
        kept, dropped = (ProductVariant.objects.get(pk=v.pk) for v in self.variants)
        self.assertFalse(kept.is_deleted)
        self.assertTrue(dropped.is_deleted)
        self.assertIsNotNone(dropped.deleted_at)


class DeleteThroughWorkerTests(CatalogMixin, TestCase):
    def setUp(self):
        self.make_catalog()

    def run_worker(self):
        call_command("process_shopify_webhooks", stdout=StringIO())

    def test_products_delete_event_succeeds(self):
        event = self.event("products/delete", {"id": 42})

        self.run_worker()

        event.refresh_from_db()
        self.assertEqual(event.status, WebhookEventStatus.SUCCEEDED)
        self.assertTrue(Product.objects.get().is_deleted)

    def test_delete_payload_without_id_goes_to_dead(self):
        event = self.event("products/delete", {"title": "no id"})

        self.run_worker()

        event.refresh_from_db()
        self.assertEqual(event.status, WebhookEventStatus.DEAD)


class DeletedProductsAreHiddenTests(CatalogMixin, APITestCase):
    def setUp(self):
        self.make_catalog()
        user = get_user_model().objects.create_user("owner", password="pw")
        ShopMembership.objects.create(user=user, shop=self.shop, role=ShopMembership.Role.OWNER)
        self.client.force_authenticate(user)
        soft_delete_product(self.shop, GID)

    def test_product_list_and_detail(self):
        self.assertEqual(self.client.get(reverse("product-list")).data["count"], 0)
        detail = self.client.get(reverse("product-detail", args=[self.product.pk]))
        self.assertEqual(detail.status_code, status.HTTP_404_NOT_FOUND)

    def test_variant_lists(self):
        for name in ("product-variant-list", "product-variant-low-stock"):
            with self.subTest(name):
                self.assertEqual(self.client.get(reverse(name)).data["count"], 0)

    def test_minimum_stock_of_a_deleted_variant_cannot_be_changed(self):
        url = reverse("product-variant-update-minimum-stock", args=[self.variants[0].pk])

        response = self.client.patch(url, {"minimum_stock": 2}, format="json")

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
