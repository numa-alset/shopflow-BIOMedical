from datetime import timedelta
from unittest.mock import Mock, patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.shopify.client import ShopifyClient
from apps.shops.models import Shop, ShopMembership
from apps.shops.serializers import ShopMembershipSerializer


@override_settings(
    SHOPIFY_CLIENT_ID="test-client-id",
    SHOPIFY_CLIENT_SECRET="test-client-secret",
    SHOPIFY_API_VERSION="2026-10",
    SHOPIFY_TOKEN_ENCRYPTION_KEY="test-encryption-key",
)
class ShopifyShopCredentialTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(
            name="Credential Shop",
            domain="credential-shop.myshopify.com",
        )

    def test_client_requires_an_explicit_active_shop(self):
        with self.assertRaisesMessage(
            ImproperlyConfigured,
            "An active Shop instance is required",
        ):
            ShopifyClient(shop=None)

        self.shop.is_active = False
        self.shop.save(update_fields=["is_active"])
        with self.assertRaisesMessage(ImproperlyConfigured, "is inactive"):
            ShopifyClient(shop=self.shop)

    @patch("apps.shopify.client.requests.post")
    def test_token_is_encrypted_and_reused_for_its_shop(self, post):
        response = Mock()
        response.json.return_value = {
            "access_token": "per-shop-secret-token",
            "expires_in": 3600,
        }
        post.return_value = response

        client = ShopifyClient(shop=self.shop)
        self.assertEqual(client.get_access_token(), "per-shop-secret-token")

        with self.connection.cursor() as cursor:
            cursor.execute(
                "SELECT shopify_access_token FROM shops_shop WHERE id = %s",
                [self.shop.pk],
            )
            stored_token = cursor.fetchone()[0]

        self.assertNotEqual(stored_token, "per-shop-secret-token")
        self.shop.refresh_from_db()
        self.assertEqual(
            self.shop.shopify_access_token,
            "per-shop-secret-token",
        )
        self.assertEqual(
            self.shop.shopify_connection_status,
            Shop.ShopifyConnectionStatus.CONNECTED,
        )
        self.assertGreater(
            self.shop.shopify_token_expires_at,
            timezone.now() + timedelta(minutes=59),
        )
        self.assertEqual(client.get_access_token(), "per-shop-secret-token")
        post.assert_called_once()

    def test_tokens_are_not_in_admin_or_membership_serialization(self):
        shop_admin = admin.site._registry[Shop]
        self.assertIn(
            "shopify_access_token",
            shop_admin.get_exclude(request=None, obj=self.shop),
        )
        membership = ShopMembership.objects.create(
            shop=self.shop,
            user=get_user_model().objects.create_user(
                username="credential-user",
                password="test-password",
            ),
            role=ShopMembership.Role.OWNER,
        )
        self.assertNotIn(
            "shopify_access_token",
            ShopMembershipSerializer(membership).data,
        )
