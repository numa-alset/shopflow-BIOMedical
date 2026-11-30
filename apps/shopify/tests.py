import base64
import hashlib
import hmac
import json

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.shopify.models import ShopifyWebhookEvent

# from django.test import TestCase, override_settings
# from rest_framework.test import APIClient

# from .client import ShopifyAPIError, ShopifyClient


# @override_settings(
#     SHOPIFY_SHOP="example-store",
#     SHOPIFY_CLIENT_ID="client-id",
#     SHOPIFY_CLIENT_SECRET="client-secret",
#     SHOPIFY_API_VERSION="2026-10",
# )
# class ShopifyClientTests(TestCase):
#     @patch("apps.shopify.client.requests.post")
#     def test_connection_fetches_shop_information(self, post):
#         post.return_value.json.side_effect = [
#             {"access_token": "access-token", "expires_in": 86400},
#             {
#                 "data": {
#                     "shop": {
#                         "name": "Example Store",
#                         "myshopifyDomain": "example-store.myshopify.com",
#                     }
#                 }
#             },
#         ]

#         shop = ShopifyClient().test_connection()

#         self.assertEqual(shop["name"], "Example Store")
#         self.assertEqual(post.call_count, 2)
#         self.assertIn(
#             "https://example-store.myshopify.com/admin/api/2026-10/graphql.json",
#             post.call_args_list[1].args,
#         )

#     @patch("apps.shopify.client.requests.post")
#     def test_graphql_errors_raise_shopify_api_error(self, post):
#         post.return_value.json.side_effect = [
#             {"access_token": "access-token", "expires_in": 86400},
#             {"errors": [{"message": "Access denied"}]},
#         ]

#         with self.assertRaises(ShopifyAPIError):
#             ShopifyClient().test_connection()


# @override_settings(
#     SHOPIFY_SHOP="example-store",
#     SHOPIFY_CLIENT_ID="client-id",
#     SHOPIFY_CLIENT_SECRET="client-secret",
#     SHOPIFY_API_VERSION="2026-10",
# )
# class ShopifyConnectionViewTests(TestCase):
#     def setUp(self):
#         self.client = APIClient()
#         self.user = self._create_user()

#     @staticmethod
#     def _create_user():
#         from django.contrib.auth import get_user_model

#         return get_user_model().objects.create_user(
#             username="shopify-test-user",
#             password="test-password",
#         )

#     @patch("apps.shopify.views.ShopifyClient.test_connection")
#     def test_authenticated_user_can_test_connection(self, test_connection):
#         self.client.force_authenticate(user=self.user)
#         test_connection.return_value = {
#             "name": "Example Store",
#             "myshopifyDomain": "example-store.myshopify.com",
#         }

#         response = self.client.post("/api/shopify/test-connection/")

#         self.assertEqual(response.status_code, 200)
#         self.assertTrue(response.data["connected"])
#         test_connection.assert_called_once_with()

#     @patch("apps.shopify.views.ShopifyClient.test_connection")
#     def test_connection_test_requires_authentication(self, test_connection):
#         response = self.client.post("/api/shopify/test-connection/")

#         self.assertEqual(response.status_code, 401)
#         test_connection.assert_not_called()


@override_settings(SHOPIFY_CLIENT_SECRET="shopify-test-secret")
class ShopifyWebhookSecurityTests(APITestCase):
    def setUp(self):
        self.url = reverse("shopify-webhook-receiver")
        self.payload = {"id": 12345, "note": "test webhook"}
        self.body = json.dumps(self.payload).encode("utf-8")

    def signed_headers(self, webhook_id="webhook-123", body=None, secret=None):
        raw_body = body if body is not None else self.body
        digest = hmac.new(
            (secret or "shopify-test-secret").encode("utf-8"),
            raw_body,
            hashlib.sha256,
        ).digest()
        return {
            "HTTP_X_SHOPIFY_HMAC_SHA256": base64.b64encode(digest).decode("utf-8"),
            "HTTP_X_SHOPIFY_TOPIC": "orders/create",
            "HTTP_X_SHOPIFY_SHOP_DOMAIN": "example-shop.myshopify.com",
            "HTTP_X_SHOPIFY_WEBHOOK_ID": webhook_id,
            "content_type": "application/json",
        }

    def test_valid_hmac_is_accepted(self):
        response = self.client.post(self.url, self.body, **self.signed_headers())

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(ShopifyWebhookEvent.objects.count(), 1)

    def test_invalid_hmac_is_rejected(self):
        headers = self.signed_headers(secret="wrong-secret")
        response = self.client.post(self.url, self.body, **headers)

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(ShopifyWebhookEvent.objects.count(), 0)

    def test_missing_hmac_is_rejected(self):
        headers = self.signed_headers()
        headers.pop("HTTP_X_SHOPIFY_HMAC_SHA256")
        response = self.client.post(self.url, self.body, **headers)

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_duplicate_webhook_id_is_not_processed_twice(self):
        headers = self.signed_headers(webhook_id="duplicate-webhook")
        first = self.client.post(self.url, self.body, **headers)
        second = self.client.post(self.url, self.body, **headers)

        self.assertEqual(first.status_code, status.HTTP_200_OK)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertTrue(second.json()["duplicate"])
        self.assertEqual(
            ShopifyWebhookEvent.objects.filter(webhook_id="duplicate-webhook").count(),
            1,
        )

    def test_invalid_json_is_rejected(self):
        body = b"{invalid"
        response = self.client.post(
            self.url,
            body,
            **self.signed_headers(body=body),
        )

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_missing_required_shopify_header_is_rejected(self):
        headers = self.signed_headers()
        headers.pop("HTTP_X_SHOPIFY_TOPIC")
        response = self.client.post(self.url, self.body, **headers)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


class ShopifyConnectionPermissionTests(APITestCase):
    def setUp(self):
        self.url = reverse("shopify-test-connection")

    def test_anonymous_user_cannot_test_connection(self):
        response = self.client.post(self.url)

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_non_staff_user_cannot_test_connection(self):
        user = get_user_model().objects.create_user(
            username="regular-shopify-user",
            password="test-password",
        )
        self.client.force_authenticate(user=user)

        response = self.client.post(self.url)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
