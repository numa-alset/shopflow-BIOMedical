import importlib
import os
import sys
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.shopify.client import ShopifyAPIError

from .domain import normalize_shop_domain
from .models import Shop, ShopMembership
from .services import check_shop_connection, disconnect_shop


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
                "connection_status": Shop.ShopifyConnectionStatus.DISCONNECTED,
                "last_checked_at": None,
            }],
        )


class ShopDomainNormalizationTests(TestCase):
    def test_bare_handle_is_stored_as_myshopify_domain(self):
        shop = Shop.objects.create(name="Nordlicht", domain="  Nordlicht-Supply ")
        self.assertEqual(shop.domain, "nordlicht-supply.myshopify.com")

    def test_url_form_is_normalized(self):
        self.assertEqual(
            normalize_shop_domain("https://nordlicht.myshopify.com/"),
            "nordlicht.myshopify.com",
        )

    def test_invalid_domain_is_rejected(self):
        for value in ["", "bad domain", "evil.com/x", "-x.myshopify.com"]:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                normalize_shop_domain(value)


class ShopConnectionServiceTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Health", domain="health-shop")

    def test_successful_check_marks_shop_connected(self):
        client = Mock()
        client.test_connection.return_value = {"name": "Health"}

        result = check_shop_connection(self.shop, client=client)

        self.shop.refresh_from_db()
        self.assertEqual(result, {"name": "Health"})
        self.assertEqual(
            self.shop.shopify_connection_status,
            Shop.ShopifyConnectionStatus.CONNECTED,
        )
        self.assertIsNotNone(self.shop.shopify_last_checked_at)
        self.assertEqual(self.shop.shopify_last_error, "")

    def test_failed_check_records_error_and_reraises(self):
        client = Mock()
        client.test_connection.side_effect = ShopifyAPIError("timeout")

        with self.assertRaises(ShopifyAPIError):
            check_shop_connection(self.shop, client=client)

        self.shop.refresh_from_db()
        self.assertEqual(
            self.shop.shopify_connection_status,
            Shop.ShopifyConnectionStatus.ERROR,
        )
        self.assertEqual(self.shop.shopify_last_error, "timeout")

    @override_settings(SHOPIFY_TOKEN_ENCRYPTION_KEY="test-key")
    def test_disconnect_clears_stored_credentials(self):
        self.shop.shopify_access_token = "secret"
        self.shop.shopify_connection_status = Shop.ShopifyConnectionStatus.CONNECTED
        self.shop.save()

        disconnect_shop(self.shop)

        self.shop.refresh_from_db()
        self.assertEqual(self.shop.shopify_access_token, "")
        self.assertIsNone(self.shop.shopify_token_expires_at)
        self.assertEqual(
            self.shop.shopify_connection_status,
            Shop.ShopifyConnectionStatus.DISCONNECTED,
        )


class ShopifyDisconnectAPITests(APITestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="API", domain="api-shop")
        self.url = reverse("shopify-disconnect")

    def _member(self, role):
        user = get_user_model().objects.create_user(
            username=f"user-{role}", password="test-password"
        )
        ShopMembership.objects.create(user=user, shop=self.shop, role=role)
        self.client.force_authenticate(user=user)

    def test_staff_cannot_disconnect(self):
        self._member(ShopMembership.Role.STAFF)
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_owner_can_disconnect(self):
        self._member(ShopMembership.Role.OWNER)
        response = self.client.post(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {"connected": False})


class ProductionSettingsTests(TestCase):
    """Production settings must refuse to start with unsafe configuration."""

    BASE_ENV = {
        "DJANGO_SECRET_KEY": "x" * 50,
        "DJANGO_ALLOWED_HOSTS": "erp.example.com",
        "SHOPIFY_TOKEN_ENCRYPTION_KEY": "token-key",
        "POSTGRES_DB": "db",
        "POSTGRES_USER": "user",
        "POSTGRES_PASSWORD": "pw",
        "POSTGRES_HOST": "localhost",
    }

    def _load(self, **overrides):
        env = {**self.BASE_ENV, **overrides}
        with patch.dict(os.environ, env, clear=False), patch(
            "dotenv.load_dotenv", return_value=False
        ):
            sys.modules.pop("config.settings.production", None)
            sys.modules.pop("config.settings.base", None)
            return importlib.import_module("config.settings.production")

    def tearDown(self):
        sys.modules.pop("config.settings.production", None)
        sys.modules.pop("config.settings.base", None)

    def test_valid_configuration_loads_with_debug_off(self):
        settings_module = self._load()
        self.assertFalse(settings_module.DEBUG)
        self.assertTrue(settings_module.SECURE_SSL_REDIRECT)

    def test_missing_values_are_rejected(self):
        for name in ["DJANGO_SECRET_KEY", "SHOPIFY_TOKEN_ENCRYPTION_KEY", "POSTGRES_PASSWORD"]:
            with self.subTest(name=name), self.assertRaises(ImproperlyConfigured):
                self._load(**{name: ""})

    def test_wildcard_allowed_hosts_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            self._load(DJANGO_ALLOWED_HOSTS="*")

    def test_num_proxies_follows_proxy_setting(self):
        direct = self._load(DJANGO_BEHIND_PROXY="", DJANGO_NUM_PROXIES="")
        behind_proxy = self._load(DJANGO_BEHIND_PROXY="true", DJANGO_NUM_PROXIES="")
        explicit = self._load(DJANGO_BEHIND_PROXY="true", DJANGO_NUM_PROXIES="2")

        self.assertEqual(direct.REST_FRAMEWORK["NUM_PROXIES"], 0)
        self.assertEqual(behind_proxy.REST_FRAMEWORK["NUM_PROXIES"], 1)
        self.assertEqual(explicit.REST_FRAMEWORK["NUM_PROXIES"], 2)

    def test_https_redirect_is_on_unless_explicitly_disabled(self):
        self.assertTrue(self._load(DJANGO_SECURE_SSL_REDIRECT="").SECURE_SSL_REDIRECT)
        self.assertFalse(self._load(DJANGO_SECURE_SSL_REDIRECT="false").SECURE_SSL_REDIRECT)

    def test_static_files_use_hashed_compressed_storage(self):
        storage = self._load().STORAGES["staticfiles"]["BACKEND"]
        self.assertEqual(storage, "whitenoise.storage.CompressedManifestStaticFilesStorage")

    def test_invalid_num_proxies_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            self._load(DJANGO_NUM_PROXIES="-1")

    def test_eager_celery_is_rejected(self):
        # Eager mode would run background tasks inside web requests (V2-14).
        with self.assertRaises(ImproperlyConfigured):
            self._load(CELERY_TASK_ALWAYS_EAGER="true")
