import os

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.products.models import Product, ProductVariant
from apps.products.selector.product_selector import (
    get_active_products,
    get_low_stock_variants,
    get_out_of_stock_variants,
    get_variant_by_sku,
)
from apps.shops.models import Shop, ShopMembership


class ProductVariantStockStatusTests(TestCase):

    def setUp(self):
        self.product = Product.objects.create(
            shopify_product_id="gid://shopify/Product/100",
            name="Test Product",
            slug="test-product",
        )

    def create_variant(self, inventory, minimum):
        return ProductVariant.objects.create(
            shopify_variant_id=f"variant-{inventory}-{minimum}",
            product=self.product,
            title="Test Variant",
            price="10.00",
            inventory_quantity=inventory,
            minimum_stock=minimum,
        )

    def test_normal_stock(self):
        variant = self.create_variant(20, 10)

        self.assertEqual(variant.stock_status, "normal")

    def test_low_stock(self):
        variant = self.create_variant(5, 10)

        self.assertEqual(variant.stock_status, "low_stock")

    def test_out_of_stock(self):
        variant = self.create_variant(0, 5)

        self.assertEqual(variant.stock_status, "out_of_stock")

    def test_negative_inventory_is_oversold(self):
        variant = self.create_variant(-1, 5)

        self.assertEqual(variant.stock_status, "oversold")

    def test_negative_inventory_without_minimum_is_oversold(self):
        variant = self.create_variant(-1, None)

        self.assertEqual(variant.stock_status, "oversold")

    def test_untracked_inventory_has_no_stock_status(self):
        variant = self.create_variant(0, 5)
        variant.inventory_tracked = False

        self.assertEqual(variant.stock_status, "not_tracked")

    def test_minimum_stock_not_configured(self):
        variant = self.create_variant(10, None)

        self.assertEqual(variant.stock_status, "not_configured")

    def test_inventory_equal_to_minimum_is_normal(self):
        variant = self.create_variant(10, 10)

        self.assertEqual(variant.stock_status, "normal")


class ProductSelectorTests(TestCase):

    def setUp(self):
        self.shop = Shop.objects.create(name="Selector Shop", domain="selector-shop")
        self.other_shop = Shop.objects.create(name="Other Shop", domain="other-shop")
        self.active_product = Product.objects.create(
            shop=self.shop,
            shopify_product_id="gid://shopify/Product/200",
            name="Active Product",
            slug="active-product",
            status="ACTIVE",
        )
        self.inactive_product = Product.objects.create(
            shop=self.shop,
            shopify_product_id="gid://shopify/Product/201",
            name="Draft Product",
            slug="draft-product",
            status="DRAFT",
        )

    def create_variant(self, product, sku, inventory, minimum=None):
        return ProductVariant.objects.create(
            shopify_variant_id=f"variant-{sku}",
            product=product,
            title=sku,
            sku=sku,
            price="10.00",
            inventory_quantity=inventory,
            minimum_stock=minimum,
        )

    def test_get_active_products_filters_by_status(self):
        self.assertQuerySetEqual(
            get_active_products(self.shop),
            [self.active_product],
        )

    def test_get_variant_by_sku_returns_matching_variant(self):
        variant = self.create_variant(self.active_product, "SKU-1", 10)

        self.assertEqual(get_variant_by_sku(self.shop, "SKU-1"), variant)
        self.assertIsNone(get_variant_by_sku(self.other_shop, "SKU-1"))

    def test_selectors_never_return_other_shops_data(self):
        foreign = Product.objects.create(
            shop=self.other_shop,
            shopify_product_id="gid://shopify/Product/200",
            name="Foreign",
            slug="active-product",
        )
        self.create_variant(foreign, "FOREIGN-LOW", 1, minimum=5)
        self.create_variant(foreign, "FOREIGN-OUT", 0)

        self.assertQuerySetEqual(get_active_products(self.shop), [self.active_product])
        self.assertFalse(get_low_stock_variants(self.shop).exists())
        self.assertFalse(get_out_of_stock_variants(self.shop).exists())

    def test_get_low_stock_variants_excludes_out_of_stock_and_unconfigured(self):
        low_stock = self.create_variant(self.active_product, "LOW", 4, minimum=5)
        self.create_variant(self.active_product, "OUT", 0, minimum=5)
        self.create_variant(self.active_product, "NO-MINIMUM", 4)
        self.create_variant(self.active_product, "NORMAL", 5, minimum=5)

        self.assertQuerySetEqual(get_low_stock_variants(self.shop), [low_stock])

    def test_get_out_of_stock_variants_includes_zero_and_negative_inventory(self):
        zero_stock = self.create_variant(self.active_product, "ZERO", 0)
        negative_stock = self.create_variant(self.active_product, "NEGATIVE", -1)
        self.create_variant(self.active_product, "IN-STOCK", 1)

        self.assertQuerySetEqual(
            get_out_of_stock_variants(self.shop),
            [negative_stock, zero_stock],
        )


class ProductInventoryAPITests(APITestCase):

    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(
            username="inventory-admin",
            email="inventory-admin@example.com",
            password="test-password",
        )
        self.client.force_authenticate(user=self.admin)
        self.shop = Shop.objects.create(
            name="Inventory Shop",
            domain="inventory-shop.myshopify.com",
        )
        ShopMembership.objects.create(
            user=self.admin,
            shop=self.shop,
            role=ShopMembership.Role.OWNER,
        )
        self.product = Product.objects.create(
            shopify_product_id="gid://shopify/Product/300",
            name="Inventory Product",
            slug="inventory-product",
            status="ACTIVE",
            shop=self.shop,
        )
        self.normal_variant = ProductVariant.objects.create(
            shopify_variant_id="variant-normal",
            product=self.product,
            title="Normal",
            sku="NORMAL-SKU",
            price="25.00",
            inventory_quantity=20,
            minimum_stock=10,
            shop=self.shop,
        )
        self.low_variant = ProductVariant.objects.create(
            shopify_variant_id="variant-low",
            product=self.product,
            title="Low",
            sku="LOW-SKU",
            price="15.00",
            inventory_quantity=5,
            minimum_stock=10,
            shop=self.shop,
        )
        self.out_variant = ProductVariant.objects.create(
            shopify_variant_id="variant-out",
            product=self.product,
            title="Out",
            sku="OUT-SKU",
            price="12.00",
            inventory_quantity=0,
            minimum_stock=10,
            shop=self.shop,
        )

    def test_product_detail_includes_variants_and_stock_status(self):
        url = reverse("product-detail", args=[self.product.id])

        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["name"], "Inventory Product")
        self.assertEqual(len(response.data["variants"]), 3)
        statuses = {
            variant["sku"]: variant["stock_status"]
            for variant in response.data["variants"]
        }
        self.assertEqual(statuses["NORMAL-SKU"], "normal")
        self.assertEqual(statuses["LOW-SKU"], "low_stock")
        self.assertEqual(statuses["OUT-SKU"], "out_of_stock")

    def test_inventory_list_returns_variant_quantities(self):
        url = reverse("product-variant-list")

        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        inventory = {
            variant["sku"]: variant["inventory_quantity"]
            for variant in response.data["results"]
        }
        self.assertEqual(inventory["NORMAL-SKU"], 20)
        self.assertEqual(inventory["LOW-SKU"], 5)
        self.assertEqual(inventory["OUT-SKU"], 0)

    def test_low_stock_filter(self):
        url = reverse("product-variant-low-stock")

        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [variant["sku"] for variant in response.data["results"]],
            ["LOW-SKU"],
        )

    def test_out_of_stock_filter(self):
        url = reverse("product-variant-out-of-stock")

        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [variant["sku"] for variant in response.data["results"]],
            ["OUT-SKU"],
        )

    def test_anonymous_user_cannot_access_inventory(self):
        self.client.force_authenticate(user=None)
        response = self.client.get(reverse("product-variant-list"))

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_non_staff_user_cannot_access_inventory(self):
        user = get_user_model().objects.create_user(
            username="regular-inventory-user",
            password="test-password",
        )
        self.client.force_authenticate(user=user)
        response = self.client.get(reverse("product-variant-list"))

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_admin_can_update_minimum_stock(self):
        self.client.force_authenticate(user=self.admin)
        url = reverse(
            "product-variant-update-minimum-stock",
            args=[self.low_variant.id],
        )

        response = self.client.patch(
            url,
            {"minimum_stock": 15},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.low_variant.refresh_from_db()
        self.assertEqual(self.low_variant.minimum_stock, 15)
        self.assertEqual(self.low_variant.stock_status, "low_stock")

    def test_staff_membership_lists_only_their_shop_products(self):
        user = get_user_model().objects.create_user(
            username="inventory-staff",
            password="test-password",
        )
        ShopMembership.objects.create(
            user=user,
            shop=self.shop,
            role=ShopMembership.Role.STAFF,
        )
        other_shop = Shop.objects.create(
            name="Other Shop",
            domain="other-inventory-shop.myshopify.com",
        )
        other_product = Product.objects.create(
            shopify_product_id="gid://shopify/Product/301",
            name="Other Shop Product",
            slug="other-shop-product",
            shop=other_shop,
        )
        self.client.force_authenticate(user=user)

        response = self.client.get(reverse("product-list"))
        other_shop_response = self.client.get(
            reverse("product-list"),
            {"shop_id": other_shop.pk},
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            [product["id"] for product in response.data["results"]],
            [self.product.pk],
        )
        self.assertEqual(other_shop_response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertNotIn(other_product.pk, [product["id"] for product in response.data["results"]])

    def test_staff_membership_cannot_update_minimum_stock(self):
        user = get_user_model().objects.create_user(
            username="inventory-readonly-staff",
            password="test-password",
        )
        ShopMembership.objects.create(
            user=user,
            shop=self.shop,
            role=ShopMembership.Role.STAFF,
        )
        self.client.force_authenticate(user=user)
        response = self.client.patch(
            reverse(
                "product-variant-update-minimum-stock",
                args=[self.low_variant.id],
            ),
            {"minimum_stock": 15},
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

class ProductCatalogIsReadOnlyTests(APITestCase):
    """Shopify is the source of truth: the ERP must not create products."""

    def test_owner_cannot_create_products_through_the_api(self):
        shop = Shop.objects.create(name="RO", domain="ro-shop")
        user = get_user_model().objects.create_user(username="ro", password="pw-123456")
        ShopMembership.objects.create(user=user, shop=shop, role=ShopMembership.Role.OWNER)
        self.client.force_authenticate(user=user)

        response = self.client.post(
            reverse("product-list"), {"name": "Local", "slug": "local"}
        )

        self.assertEqual(response.status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertFalse(Product.objects.exists())


class SeedDemoDataTests(TestCase):
    """The assignment's sample table must produce the expected stock statuses."""

    def test_sample_data_statuses_and_idempotency(self):
        from django.core.management import call_command

        call_command("seed_demo_data", stdout=open(os.devnull, "w"))
        call_command("seed_demo_data", stdout=open(os.devnull, "w"))

        statuses = {v.sku: v.stock_status for v in ProductVariant.objects.all()}
        self.assertEqual(statuses, {
            "NL-ZELT-2P": "normal",          # 18 >= 15
            "NL-LAMPE-01": "normal",         # 40 >= 20
            "NL-FLASCHE-75": "low_stock",    # 3 < 50
            "NL-KOCHER-X": "not_configured", # no minimum defined
        })
        self.assertEqual(Product.objects.count(), 4)
