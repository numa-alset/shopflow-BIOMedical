"""Shopify API client resilience (V2-24)."""

from datetime import timedelta
from unittest.mock import Mock, patch

import requests
from django.test import TestCase, override_settings
from django.utils import timezone
from requests.structures import CaseInsensitiveDict

from apps.shopify.client import (
    ShopifyAPIError,
    ShopifyClient,
    ShopifyPermanentError,
    ShopifyRetryableError,
    raise_for_user_errors,
)
from apps.shopify.services.retry_policy import is_retryable
from apps.shops.models import Shop

POST = "apps.shopify.client.requests.post"
SLEEP = "apps.shopify.client.time.sleep"
SETTINGS = dict(
    SHOPIFY_CLIENT_ID="client-id",
    SHOPIFY_CLIENT_SECRET="client-secret",
    SHOPIFY_API_VERSION="2026-01",
    SHOPIFY_HTTP_CONNECT_TIMEOUT_SECONDS=5,
    SHOPIFY_HTTP_READ_TIMEOUT_SECONDS=30,
    SHOPIFY_HTTP_MAX_RETRIES=3,
    SHOPIFY_HTTP_MAX_RETRY_WAIT_SECONDS=10,
)
OK = {"data": {"shop": {"name": "Shop"}}}


def response(status=200, json=None, headers=None):
    resp = Mock()
    resp.status_code = status
    resp.headers = CaseInsensitiveDict(headers or {})
    resp.json.return_value = json if json is not None else OK
    return resp


def throttled(requested=100, available=20.0, restore_rate=100.0):
    return {
        "errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}],
        "extensions": {
            "cost": {
                "requestedQueryCost": requested,
                "throttleStatus": {
                    "maximumAvailable": 2000.0,
                    "currentlyAvailable": available,
                    "restoreRate": restore_rate,
                },
            }
        },
    }


@override_settings(**SETTINGS)
class ClientTestCase(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(
            name="Shop",
            domain="resilient.myshopify.com",
            shopify_access_token="cached-token",
            shopify_token_expires_at=timezone.now() + timedelta(hours=1),
        )
        self.client_api = ShopifyClient(shop=self.shop)

    def query(self):
        return self.client_api.graphql("query { shop { name } }")


class HttpRetryTests(ClientTestCase):
    @patch(SLEEP)
    @patch(POST)
    def test_429_waits_for_retry_after_then_succeeds(self, post, sleep):
        post.side_effect = [response(429, headers={"Retry-After": "2.0"}), response()]

        self.assertEqual(self.query(), OK["data"])

        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(2.0)

    @patch(SLEEP)
    @patch(POST)
    def test_server_errors_are_retried_with_backoff(self, post, sleep):
        post.side_effect = [response(503), response(502), response()]

        self.assertEqual(self.query(), OK["data"])

        self.assertEqual(post.call_count, 3)
        self.assertEqual(sleep.call_count, 2)

    @patch(SLEEP)
    @patch(POST)
    def test_server_errors_give_up_after_max_retries_as_retryable(self, post, sleep):
        post.return_value = response(500)

        with self.assertRaises(ShopifyRetryableError):
            self.query()

        self.assertEqual(post.call_count, 4)  # first try + 3 retries

    @patch(SLEEP)
    @patch(POST)
    def test_retry_after_longer_than_max_wait_is_left_to_the_event_retry(self, post, sleep):
        post.return_value = response(429, headers={"Retry-After": "120"})

        with self.assertRaises(ShopifyRetryableError):
            self.query()

        self.assertEqual(post.call_count, 1)
        sleep.assert_not_called()

    @patch(SLEEP)
    @patch(POST)
    def test_client_errors_are_permanent_and_not_retried(self, post, sleep):
        for status in (400, 403, 404, 422):
            with self.subTest(status=status):
                post.reset_mock()
                post.return_value = response(status)

                with self.assertRaises(ShopifyPermanentError):
                    self.query()

                self.assertEqual(post.call_count, 1)
        sleep.assert_not_called()

    @patch(SLEEP)
    @patch(POST)
    def test_timeouts_are_retried(self, post, sleep):
        post.side_effect = [requests.Timeout("read timed out"), response()]

        self.assertEqual(self.query(), OK["data"])
        self.assertEqual(post.call_count, 2)

    @patch(SLEEP)
    @patch(POST)
    def test_connection_errors_give_up_as_retryable(self, post, sleep):
        post.side_effect = requests.ConnectionError("connection refused")

        with self.assertRaises(ShopifyRetryableError):
            self.query()

        self.assertEqual(post.call_count, 4)

    @patch(POST)
    def test_connect_and_read_timeouts_are_separate(self, post):
        post.return_value = response()

        self.query()

        self.assertEqual(post.call_args.kwargs["timeout"], (5, 30))


class GraphQLThrottleTests(ClientTestCase):
    @patch(SLEEP)
    @patch(POST)
    def test_throttled_query_waits_for_the_budget_then_retries(self, post, sleep):
        post.side_effect = [response(json=throttled(100, 20.0, 100.0)), response()]

        self.assertEqual(self.query(), OK["data"])

        self.assertEqual(post.call_count, 2)
        self.assertAlmostEqual(sleep.call_args.args[0], 0.8, places=2)  # (100 - 20) / 100

    @patch(SLEEP)
    @patch(POST)
    def test_throttled_too_long_is_retryable(self, post, sleep):
        post.return_value = response(json=throttled(1000, 0.0, 50.0))  # 20s > max wait

        with self.assertRaises(ShopifyRetryableError):
            self.query()

        sleep.assert_not_called()

    @patch("apps.shopify.client.time.monotonic", return_value=1000.0)
    @patch(SLEEP)
    @patch(POST)
    def test_waits_before_a_query_when_the_budget_is_low(self, post, sleep, monotonic):
        low_budget = {
            **OK,
            "extensions": {
                "cost": {
                    "requestedQueryCost": 110,
                    "throttleStatus": {
                        "maximumAvailable": 2000.0,
                        "currentlyAvailable": 10.0,
                        "restoreRate": 50.0,
                    },
                }
            },
        }
        post.side_effect = [response(json=low_budget), response()]

        self.query()
        sleep.assert_not_called()
        self.query()

        self.assertAlmostEqual(sleep.call_args.args[0], 2.0, places=2)  # (110 - 10) / 50

    @patch(SLEEP)
    @patch(POST)
    def test_other_graphql_errors_are_permanent(self, post, sleep):
        post.return_value = response(
            json={"errors": [{"message": "Field 'nope' doesn't exist", "extensions": {}}]}
        )

        with self.assertRaises(ShopifyPermanentError) as caught:
            self.query()

        self.assertIn("Field 'nope' doesn't exist", str(caught.exception))
        self.assertEqual(post.call_count, 1)

    def test_user_errors_are_permanent(self):
        with self.assertRaises(ShopifyPermanentError) as caught:
            raise_for_user_errors(
                {"userErrors": [{"field": ["topic"], "message": "Address is invalid"}]},
                "webhookSubscriptionCreate",
            )

        self.assertIn("Address is invalid", str(caught.exception))
        raise_for_user_errors({"userErrors": []}, "ok")  # no error


class TokenTests(ClientTestCase):
    @patch(SLEEP)
    @patch(POST)
    def test_401_refreshes_the_token_once_and_retries(self, post, sleep):
        post.side_effect = [
            response(401),
            response(json={"access_token": "fresh-token", "expires_in": 3600}),
            response(),
        ]

        self.assertEqual(self.query(), OK["data"])

        last_headers = post.call_args_list[-1].kwargs["headers"]
        self.assertEqual(last_headers["X-Shopify-Access-Token"], "fresh-token")
        self.shop.refresh_from_db()
        self.assertEqual(self.shop.shopify_access_token, "fresh-token")

    @patch(SLEEP)
    @patch(POST)
    def test_second_401_is_permanent_and_never_shows_the_token(self, post, sleep):
        post.side_effect = [
            response(401),
            response(json={"access_token": "fresh-token", "expires_in": 3600}),
            response(401),
        ]

        with self.assertRaises(ShopifyPermanentError) as caught:
            self.query()

        message = str(caught.exception)
        self.assertNotIn("fresh-token", message)
        self.assertNotIn("cached-token", message)

    @patch(POST)
    def test_token_refreshed_by_another_worker_is_reused(self, post):
        # This client's copy is expired, but another worker already stored a new token.
        self.client_api.shop_record.shopify_token_expires_at = timezone.now() - timedelta(1)
        Shop.objects.filter(pk=self.shop.pk).update(
            shopify_token_expires_at=timezone.now() + timedelta(hours=1)
        )

        token = self.client_api.get_access_token()

        self.assertEqual(token, "cached-token")
        post.assert_not_called()

    @patch(SLEEP)
    @patch(POST)
    def test_rejected_token_endpoint_is_permanent(self, post, sleep):
        Shop.objects.filter(pk=self.shop.pk).update(shopify_token_expires_at=None)
        self.client_api.shop_record.shopify_token_expires_at = None
        post.return_value = response(400, json={"error": "invalid_client"})

        with self.assertRaises(ShopifyPermanentError):
            self.client_api.get_access_token()

        self.assertEqual(post.call_count, 1)


class RetryPolicyIntegrationTests(TestCase):
    def test_error_types_map_to_the_webhook_retry_policy(self):
        self.assertFalse(is_retryable(ShopifyPermanentError("404")))
        self.assertTrue(is_retryable(ShopifyRetryableError("503")))
        self.assertTrue(is_retryable(ShopifyAPIError("invalid JSON")))


class StatusCodeTests(ClientTestCase):
    @patch(SLEEP)
    @patch(POST)
    def test_errors_carry_the_http_status(self, post, sleep):
        post.return_value = response(404)

        with self.assertRaises(ShopifyPermanentError) as caught:
            self.query()

        self.assertEqual(caught.exception.status_code, 404)
