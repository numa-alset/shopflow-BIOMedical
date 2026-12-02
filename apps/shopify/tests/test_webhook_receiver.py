import base64
import hashlib
import hmac
import json
from datetime import datetime
from datetime import timezone as dt_timezone

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase

from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shops.models import Shop


@override_settings(SHOPIFY_CLIENT_SECRET="shopify-test-secret")
class ShopifyWebhookSecurityTests(APITestCase):
    def setUp(self):
        self.url = reverse("shopify-webhook-receiver")
        self.payload = {"id": 12345, "note": "test webhook"}
        self.body = json.dumps(self.payload).encode("utf-8")
        self.shop = Shop.objects.create(
            name="Webhook Shop",
            domain="example-shop.myshopify.com",
        )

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

    def test_new_event_is_stored_as_pending_with_trigger_time(self):
        headers = self.signed_headers()
        headers["HTTP_X_SHOPIFY_TRIGGERED_AT"] = "2026-12-02T10:15:30.123Z"

        self.client.post(self.url, self.body, **headers)

        event = ShopifyWebhookEvent.objects.get()
        self.assertEqual(event.status, WebhookEventStatus.PENDING)
        self.assertEqual(
            event.triggered_at,
            datetime(2026, 12, 2, 10, 15, 30, 123000, tzinfo=dt_timezone.utc),
        )

    def test_unparseable_trigger_time_is_ignored(self):
        headers = self.signed_headers()
        headers["HTTP_X_SHOPIFY_TRIGGERED_AT"] = "not-a-date"

        response = self.client.post(self.url, self.body, **headers)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIsNone(ShopifyWebhookEvent.objects.get().triggered_at)

    def test_unknown_shop_domain_is_rejected(self):
        headers = self.signed_headers()
        headers["HTTP_X_SHOPIFY_SHOP_DOMAIN"] = "unknown.myshopify.com"

        response = self.client.post(self.url, self.body, **headers)

        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(ShopifyWebhookEvent.objects.count(), 0)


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


@override_settings(SHOPIFY_CLIENT_SECRET="shopify-test-secret")
class WebhookShopLookupTests(APITestCase):
    def test_shop_saved_with_bare_handle_still_receives_webhooks(self):
        shop = Shop.objects.create(name="Bare", domain="bare-handle")
        body = b'{"id": 1}'
        digest = hmac.new(b"shopify-test-secret", body, hashlib.sha256).digest()

        response = self.client.post(
            reverse("shopify-webhook-receiver"),
            data=body,
            content_type="application/json",
            HTTP_X_SHOPIFY_HMAC_SHA256=base64.b64encode(digest).decode(),
            HTTP_X_SHOPIFY_TOPIC="orders/create",
            HTTP_X_SHOPIFY_SHOP_DOMAIN="Bare-Handle.myshopify.com",
            HTTP_X_SHOPIFY_WEBHOOK_ID="wh-1",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(ShopifyWebhookEvent.objects.get().shop, shop)
