from decimal import Decimal

from django.db import IntegrityError, transaction
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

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
        Order.objects.create(
            shopify_order_id="order-security-test",
            customer_email="private@example.com",
            total=Decimal("25.00"),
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

    def test_staff_user_can_list_orders(self):
        user = get_user_model().objects.create_superuser(
            username="order-admin",
            email="order-admin@example.com",
            password="test-password",
        )
        self.client.force_authenticate(user=user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data[0]["customer_email"], "private@example.com")
