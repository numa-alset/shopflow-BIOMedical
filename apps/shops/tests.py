from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from .models import Shop, ShopMembership


class ShopMembershipModelTests(TestCase):
    def test_user_can_belong_to_multiple_shops(self):
        user = get_user_model().objects.create_user(
            username="multi-shop-user",
            password="test-password",
        )
        first_shop = Shop.objects.create(
            name="First Shop",
            domain="first.myshopify.com",
        )
        second_shop = Shop.objects.create(
            name="Second Shop",
            domain="second.myshopify.com",
        )

        ShopMembership.objects.create(
            user=user,
            shop=first_shop,
            role=ShopMembership.Role.OWNER,
        )
        ShopMembership.objects.create(
            user=user,
            shop=second_shop,
            role=ShopMembership.Role.STAFF,
        )

        self.assertEqual(user.shop_memberships.count(), 2)


class ShopListAPITests(APITestCase):
    def test_user_sees_only_active_shops_they_belong_to(self):
        user = get_user_model().objects.create_user(
            username="shop-list-user",
            password="test-password",
        )
        shop = Shop.objects.create(
            name="Assigned Shop",
            domain="assigned.myshopify.com",
        )
        inactive_shop = Shop.objects.create(
            name="Inactive Shop",
            domain="inactive.myshopify.com",
            is_active=False,
        )
        ShopMembership.objects.create(
            user=user,
            shop=shop,
            role=ShopMembership.Role.STAFF,
        )
        ShopMembership.objects.create(
            user=user,
            shop=inactive_shop,
            role=ShopMembership.Role.ADMIN,
        )
        self.client.force_authenticate(user=user)

        response = self.client.get(reverse("shop-list"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(
            response.data,
            [{
                "id": shop.pk,
                "name": shop.name,
                "domain": shop.domain,
                "role": ShopMembership.Role.STAFF,
            }],
        )
