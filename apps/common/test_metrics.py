"""Prometheus metrics and OpenTelemetry spans (V2-21)."""

import base64
import hashlib
import hmac
import json
import time
from datetime import timedelta
from unittest.mock import Mock, patch

from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.utils import timezone
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import REGISTRY
from requests.structures import CaseInsensitiveDict

from apps.common import tracing
from apps.notifications import services as notification_services
from apps.notifications.events import Channel, EventType, Severity
from apps.notifications.models import Notification
from apps.shopify.client import ShopifyClient, ShopifyRetryableError
from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shopify.services.webhook_worker import run_claimed_event
from apps.shops.models import Shop

SECRET = "metrics-test-secret"


def sample(name, **labels):
    return REGISTRY.get_sample_value(name, labels) or 0.0


class Delta:
    """Read a counter before and after a block."""

    def __init__(self, name, **labels):
        self.name, self.labels = name, labels

    def __enter__(self):
        self.before = sample(self.name, **self.labels)
        return self

    def __exit__(self, *exc):
        self.value = sample(self.name, **self.labels) - self.before


def http_response(status=200, body=None):
    resp = Mock()
    resp.status_code = status
    resp.headers = CaseInsensitiveDict({})
    resp.json.return_value = body if body is not None else {"data": {"shop": {"name": "S"}}}
    return resp


@override_settings(SHOPIFY_CLIENT_SECRET=SECRET, CELERY_TASK_ALWAYS_EAGER=True)
class ReceiverMetricsTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="M", domain="metrics.myshopify.com")

    def post(self, webhook_id="m-1", signature=None, domain="metrics.myshopify.com"):
        body = json.dumps({"id": 1}).encode()
        digest = hmac.new(SECRET.encode(), body, hashlib.sha256).digest()
        return self.client.post(
            "/api/shopify/webhooks/",
            data=body,
            content_type="application/json",
            HTTP_X_SHOPIFY_HMAC_SHA256=signature or base64.b64encode(digest).decode(),
            HTTP_X_SHOPIFY_TOPIC="customers/data_request",
            HTTP_X_SHOPIFY_SHOP_DOMAIN=domain,
            HTTP_X_SHOPIFY_WEBHOOK_ID=webhook_id,
        )

    @patch("apps.shopify.views.enqueue_event")
    def test_counts_stored_duplicate_and_rejected(self, enqueue):
        topic = "customers/data_request"
        name = "shopflow_webhooks_received_total"
        with Delta(name, topic=topic, result="stored") as stored, \
                Delta(name, topic=topic, result="duplicate") as duplicate, \
                Delta(name, topic="unknown", result="rejected_signature") as bad_sig, \
                Delta(name, topic=topic, result="rejected_shop") as bad_shop:
            self.post("m-1")
            self.post("m-1")
            self.post("m-2", signature="bm9wZQ==")
            self.post("m-3", domain="nobody.myshopify.com")
        self.assertEqual(
            (stored.value, duplicate.value, bad_sig.value, bad_shop.value), (1, 1, 1, 1)
        )


class WorkerMetricsTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="W", domain="worker.myshopify.com")

    def event(self, topic="orders/create", attempts=1):
        return ShopifyWebhookEvent.objects.create(
            shop=self.shop, webhook_id=f"w-{time.monotonic_ns()}", topic=topic,
            shop_domain=self.shop.domain, payload={}, status=WebhookEventStatus.PROCESSING,
            attempts=attempts,
        )

    @patch("apps.shopify.services.webhook_worker.process_webhook_event")
    def test_success_counts_and_times_the_attempt(self, handler):
        name = "shopflow_webhooks_processed_total"
        hist = "shopflow_webhook_processing_seconds_count"
        with Delta(name, topic="orders/create", outcome="succeeded") as ok, \
                Delta(hist, topic="orders/create") as timed:
            run_claimed_event(self.event())
        self.assertEqual((ok.value, timed.value), (1, 1))

    @patch("apps.shopify.services.webhook_worker.notify_webhook_dead")
    @patch("apps.shopify.services.webhook_worker.process_webhook_event",
           side_effect=ValidationError("bad"))
    def test_dead_is_counted(self, handler, notify):
        with Delta("shopflow_webhooks_processed_total", topic="orders/create",
                   outcome="dead") as dead:
            run_claimed_event(self.event())
        self.assertEqual(dead.value, 1)

    @patch("apps.shopify.services.webhook_worker.schedule_retry")
    @patch("apps.shopify.services.webhook_worker.process_webhook_event",
           side_effect=ShopifyRetryableError("503"))
    def test_retry_is_counted(self, handler, schedule):
        with Delta("shopflow_webhooks_processed_total", topic="orders/create",
                   outcome="retry") as retry:
            run_claimed_event(self.event())
        self.assertEqual(retry.value, 1)


@override_settings(
    SHOPIFY_CLIENT_ID="id", SHOPIFY_CLIENT_SECRET="secret", SHOPIFY_API_VERSION="2026-01",
    SHOPIFY_HTTP_MAX_RETRIES=1, SHOPIFY_HTTP_MAX_RETRY_WAIT_SECONDS=10,
)
class ShopifyClientMetricsTests(TestCase):
    def setUp(self):
        shop = Shop.objects.create(
            name="C", domain="client.myshopify.com", shopify_access_token="token",
            shopify_token_expires_at=timezone.now() + timedelta(hours=1),
        )
        self.api = ShopifyClient(shop=shop)

    @patch("apps.shopify.client.time.sleep")
    @patch("apps.shopify.client.requests.post")
    def test_counts_status_latency_and_429(self, post, sleep):
        post.side_effect = [http_response(429), http_response(200)]
        name = "shopflow_shopify_requests_total"
        with Delta(name, operation="graphql", status="429") as throttled_status, \
                Delta(name, operation="graphql", status="2xx") as ok, \
                Delta("shopflow_shopify_throttled_total", operation="graphql",
                      kind="http_429") as throttled, \
                Delta("shopflow_shopify_request_seconds_count", operation="graphql") as timed:
            self.api.graphql("query { shop { name } }")
        self.assertEqual(
            (throttled_status.value, ok.value, throttled.value, timed.value), (1, 1, 1, 2)
        )

    @patch("apps.shopify.client.time.sleep")
    @patch("apps.shopify.client.requests.post")
    def test_graphql_throttled_is_counted(self, post, sleep):
        throttled_body = {"errors": [{"message": "Throttled",
                                      "extensions": {"code": "THROTTLED"}}]}
        post.side_effect = [http_response(200, throttled_body), http_response(200)]
        with Delta("shopflow_shopify_throttled_total", operation="graphql",
                   kind="graphql") as throttled:
            self.api.graphql("query { shop { name } }")
        self.assertEqual(throttled.value, 1)


@override_settings(
    SLACK_WEBHOOK_URL="", EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"
)
class NotificationMetricsTests(TestCase):
    @patch("apps.notifications.services.enqueue_send")
    def test_sent_and_skipped_are_counted(self, enqueue):
        lonely = Shop.objects.create(name="L", domain="lonely-metrics.myshopify.com")
        notification_services.notify(
            shop=lonely, event_type=EventType.SHOP_UNINSTALLED, severity=Severity.CRITICAL,
            title="t", body="b", dedupe_key="metrics-1",
        )
        notification = Notification.objects.get(channel=Channel.EMAIL)
        with Delta("shopflow_notifications_total", channel="email", outcome="skipped") as skipped:
            notification_services.send(notification.pk)
        self.assertEqual(skipped.value, 1)


@override_settings(METRICS_ENABLED=True, METRICS_TOKEN="", CELERY_TASK_ALWAYS_EAGER=True)
class MetricsEndpointTests(TestCase):
    def setUp(self):
        shop = Shop.objects.create(name="E", domain="endpoint.myshopify.com")
        for status in ("dead", "dead", "succeeded"):
            ShopifyWebhookEvent.objects.create(
                shop=shop, webhook_id=f"e-{time.monotonic_ns()}", topic="orders/create",
                shop_domain=shop.domain, payload={}, status=status,
            )

    def test_loopback_gets_metrics_with_state_gauges(self):
        response = self.client.get("/metrics", REMOTE_ADDR="127.0.0.1")
        self.assertEqual(response.status_code, 200)
        text = response.content.decode()
        self.assertIn('shopflow_webhook_events{status="dead"} 2.0', text)
        self.assertIn('shopflow_notifications{status="failed"} 0.0', text)
        self.assertIn("shopflow_webhooks_received_total", text)

    def test_private_network_is_allowed_public_is_not(self):
        self.assertEqual(self.client.get("/metrics", REMOTE_ADDR="10.0.3.7").status_code, 200)
        self.assertEqual(self.client.get("/metrics", REMOTE_ADDR="8.8.8.8").status_code, 403)

    def test_request_through_a_proxy_needs_the_token(self):
        response = self.client.get(
            "/metrics", REMOTE_ADDR="127.0.0.1", HTTP_X_FORWARDED_FOR="8.8.8.8"
        )
        self.assertEqual(response.status_code, 403)

    @override_settings(METRICS_TOKEN="scrape-me")
    def test_token_mode(self):
        self.assertEqual(self.client.get("/metrics", REMOTE_ADDR="127.0.0.1").status_code, 403)
        response = self.client.get(
            "/metrics", REMOTE_ADDR="8.8.8.8", HTTP_AUTHORIZATION="Bearer scrape-me"
        )
        self.assertEqual(response.status_code, 200)

    def test_works_without_allowed_host_and_https(self):
        response = self.client.get("/metrics", REMOTE_ADDR="10.0.0.2", HTTP_HOST="web:8000")
        self.assertEqual(response.status_code, 200)

    @override_settings(METRICS_ENABLED=False)
    def test_disabled(self):
        self.assertEqual(self.client.get("/metrics", REMOTE_ADDR="127.0.0.1").status_code, 404)

    @override_settings(CELERY_TASK_ALWAYS_EAGER=False, CELERY_BROKER_URL="redis://redis:6379/0")
    def test_queue_depth_from_redis(self):
        fake = Mock()
        fake.llen.side_effect = lambda queue: {"webhooks": 7}.get(queue, 0)
        with patch("redis.Redis.from_url", return_value=fake):
            text = self.client.get("/metrics", REMOTE_ADDR="127.0.0.1").content.decode()
        self.assertIn('shopflow_celery_queue_depth{queue="webhooks"} 7.0', text)

    @override_settings(CELERY_TASK_ALWAYS_EAGER=False, CELERY_BROKER_URL="redis://redis:6379/0")
    def test_redis_down_does_not_break_the_scrape(self):
        with patch("redis.Redis.from_url", side_effect=OSError("refused")):
            response = self.client.get("/metrics", REMOTE_ADDR="127.0.0.1")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("shopflow_celery_queue_depth{", response.content.decode())


_EXPORTER = InMemorySpanExporter()


class TracingTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        tracing.setup_tracing(_EXPORTER, instrument=False)

    def setUp(self):
        _EXPORTER.clear()
        self.shop = Shop.objects.create(name="T", domain="tracing.myshopify.com")

    def spans(self, name):
        return [s for s in _EXPORTER.get_finished_spans() if s.name == name]

    @patch("apps.shopify.services.webhook_worker.process_webhook_event")
    def test_webhook_processing_span_carries_the_correlation_id(self, handler):
        event = ShopifyWebhookEvent.objects.create(
            shop=self.shop, webhook_id="t-1", topic="orders/create", shop_domain=self.shop.domain,
            payload={}, status=WebhookEventStatus.PROCESSING, attempts=1,
        )
        run_claimed_event(event)
        (span,) = self.spans("webhook.process")
        self.assertEqual(span.attributes["shopflow.correlation_id"], str(event.correlation_id))
        self.assertEqual(span.attributes["shopflow.topic"], "orders/create")
        self.assertEqual(span.attributes["shopflow.outcome"], "succeeded")

    @override_settings(SLACK_WEBHOOK_URL="",
                       EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    @patch("apps.notifications.services.enqueue_send")
    def test_notification_send_span(self, enqueue):
        notification_services.notify(
            shop=self.shop, event_type=EventType.SHOP_UNINSTALLED, severity=Severity.CRITICAL,
            title="t", body="b", dedupe_key="trace-1",
        )
        notification_services.send(Notification.objects.get().pk)
        (span,) = self.spans("notification.send")
        self.assertEqual(span.attributes["shopflow.channel"], "email")
        self.assertEqual(span.attributes["shopflow.outcome"], "skipped")

    @override_settings(SHOPIFY_CLIENT_ID="id", SHOPIFY_CLIENT_SECRET="secret",
                       SHOPIFY_API_VERSION="2026-01")
    @patch("apps.shopify.client.requests.post", return_value=http_response(200))
    def test_shopify_graphql_span_is_a_child_of_the_webhook_span(self, post):
        shop = Shop.objects.create(
            name="G", domain="graph.myshopify.com", shopify_access_token="token",
            shopify_token_expires_at=timezone.now() + timedelta(hours=1),
        )
        with tracing.span("webhook.process", correlation_id="abc") as parent:
            ShopifyClient(shop=shop).graphql("query { shop { name } }")
        (child,) = self.spans("shopify.graphql")
        self.assertEqual(child.parent.span_id, parent.get_span_context().span_id)

    def test_tracing_is_off_without_an_exporter_setting(self):
        with patch.dict("os.environ", {}, clear=True):
            self.assertFalse(tracing.tracing_enabled())
