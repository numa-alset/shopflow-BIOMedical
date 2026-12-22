from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from apps.shops.models import Shop, ShopMembership

from .models import Order, OrderItem


class OrderModelTests(TestCase):
    def test_shopify_order_id_has_no_generated_default(self):
        field = Order._meta.get_field("shopify_order_id")

        self.assertFalse(field.has_default())

    def test_line_item_can_preserve_shopify_data_without_local_variant(self):
        order = Order.objects.create(shopify_order_id="shopify-order-123")
        item = OrderItem.objects.create(
            order=order,
            shopify_variant_id="shopify-variant-456",
            sku_snapshot="SKU-123",
            product_title_snapshot="Test product",
            quantity=2,
            unit_price=Decimal("12.50"),
        )

        self.assertIsNone(item.variant)
        self.assertEqual(item.shopify_variant_id, "shopify-variant-456")
        self.assertEqual(item.sku_snapshot, "SKU-123")
        self.assertEqual(item.product_title_snapshot, "Test product")
        self.assertEqual(item.subtotal, Decimal("25.00"))

    def test_shopify_order_id_must_be_unique(self):
        Order.objects.create(shopify_order_id="123456")

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Order.objects.create(shopify_order_id="123456")


class OrderListAPITests(APITestCase):
    def setUp(self):
        self.url = reverse("order-list")
        self.shop = Shop.objects.create(
            name="Order Shop",
            domain="order-shop.myshopify.com",
        )
        Order.objects.create(
            shopify_order_id="order-security-test",
            customer_email="private@example.com",
            total=Decimal("25.00"),
            shop=self.shop,
        )
        self.other_shop = Shop.objects.create(
            name="Other Order Shop",
            domain="other-order-shop.myshopify.com",
        )
        Order.objects.create(
            shopify_order_id="other-order-security-test",
            customer_email="other-private@example.com",
            total=Decimal("15.00"),
            shop=self.other_shop,
        )

    def test_anonymous_user_cannot_list_orders(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_non_staff_user_cannot_list_orders(self):
        user = get_user_model().objects.create_user(
            username="regular-order-user",
            password="test-password",
        )
        self.client.force_authenticate(user=user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_shop_member_can_list_only_their_orders(self):
        user = get_user_model().objects.create_superuser(
            username="order-admin",
            email="order-admin@example.com",
            password="test-password",
        )
        ShopMembership.objects.create(
            user=user,
            shop=self.shop,
            role=ShopMembership.Role.ADMIN,
        )
        self.client.force_authenticate(user=user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["results"][0]["customer_email"], "private@example.com")
        self.assertEqual(len(response.data["results"]), 1)

    def test_member_cannot_select_another_shops_orders(self):
        user = get_user_model().objects.create_user(
            username="order-staff",
            password="test-password",
        )
        ShopMembership.objects.create(
            user=user,
            shop=self.shop,
            role=ShopMembership.Role.STAFF,
        )
        self.client.force_authenticate(user=user)

        response = self.client.get(self.url, {"shop_id": self.other_shop.pk})

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_newest_shopify_order_first_and_deleted_orders_hidden(self):
        user = get_user_model().objects.create_user(username="reader", password="test-password")
        ShopMembership.objects.create(user=user, shop=self.shop, role=ShopMembership.Role.STAFF)
        self.client.force_authenticate(user=user)
        # Imported later than the order from setUp, but placed long before it.
        Order.objects.create(
            shopify_order_id="imported", shop=self.shop, name="#1001", financial_status="paid",
            fulfillment_status="unfulfilled",
            shopify_created_at=timezone.now() - timedelta(days=30),
        )
        Order.objects.create(shopify_order_id="gone", shop=self.shop, is_deleted=True)

        results = self.client.get(self.url).data["results"]

        self.assertEqual(
            [order["shopify_order_id"] for order in results], ["order-security-test", "imported"]
        )
        self.assertEqual(results[1]["name"], "#1001")
        self.assertEqual(results[1]["financial_status"], "paid")
        self.assertEqual(results[1]["fulfillment_status"], "unfulfilled")
        self.assertIn("shopify_created_at", results[1])


class OrderAdminTests(TestCase):
    """Orders come from Shopify only: the admin shows them, nothing more."""

    def setUp(self):
        self.client.force_login(
            get_user_model().objects.create_superuser(username="root", password="test-password")
        )
        shop = Shop.objects.create(name="Admin Shop", domain="admin-shop.myshopify.com")
        self.order = Order.objects.create(
            shopify_order_id="gid://shopify/Order/1", shop=shop, total=Decimal("25.00")
        )
        self.item = OrderItem.objects.create(
            order=self.order, quantity=1, unit_price=Decimal("25.00")
        )

    def test_orders_and_items_can_be_viewed(self):
        for name, pk in (("order", self.order.pk), ("orderitem", self.item.pk)):
            with self.subTest(model=name):
                self.assertEqual(
                    self.client.get(reverse(f"admin:orders_{name}_changelist")).status_code, 200
                )
                page = self.client.get(reverse(f"admin:orders_{name}_change", args=[pk]))
                self.assertEqual(page.status_code, 200)
                self.assertNotContains(page, 'name="_save"')

    def test_orders_and_items_cannot_be_added_changed_or_deleted(self):
        for name, pk in (("order", self.order.pk), ("orderitem", self.item.pk)):
            with self.subTest(model=name):
                self.assertEqual(
                    self.client.get(reverse(f"admin:orders_{name}_add")).status_code, 403
                )
                change = reverse(f"admin:orders_{name}_change", args=[pk])
                self.assertEqual(self.client.post(change, {"quantity": 5}).status_code, 403)
                delete = reverse(f"admin:orders_{name}_delete", args=[pk])
                self.assertEqual(self.client.post(delete, {"post": "yes"}).status_code, 403)
        self.assertTrue(OrderItem.objects.filter(pk=self.item.pk, quantity=1).exists())
