"""Sentry error tracking (V2-28)."""

from io import StringIO
from unittest.mock import patch

import sentry_sdk
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from sentry_sdk.transport import Transport

from apps.common.sentry import DATA_COLLECTION, init_sentry, scrub_event
from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shops.models import Shop

WORKER = "apps.shopify.management.commands.process_shopify_webhooks.process_webhook_event"


class CapturingTransport(Transport):
    """Keeps events in memory instead of sending them."""

    def __init__(self, options=None):
        super().__init__(options)
        self.events = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            if item.type == "event":
                self.events.append(item.payload.json)


class SentryTestMixin:
    def start_sentry(self):
        self.transport = CapturingTransport()
        init_sentry(
            dsn="https://public@sentry.example.invalid/1",
            environment="test",
            release="abc1234",
            transport=self.transport,
        )
        self.addCleanup(lambda: sentry_sdk.init(dsn=None))

    def events(self):
        sentry_sdk.flush()
        return self.transport.events


class InitTests(SimpleTestCase):
    def test_disabled_without_dsn(self):
        self.assertFalse(init_sentry(dsn="", environment="test"))

    def test_celery_task_errors_are_reported(self):
        with patch("apps.common.sentry.sentry_sdk.init") as init:
            init_sentry(dsn="https://key@example.ingest.sentry.io/1", environment="test")

        names = {type(i).__name__ for i in init.call_args.kwargs["integrations"]}
        self.assertIn("CeleryIntegration", names)

    def test_data_collection_keeps_personal_data_out(self):
        self.assertFalse(DATA_COLLECTION["user_info"])
        self.assertEqual(DATA_COLLECTION["http_bodies"], [])
        self.assertFalse(DATA_COLLECTION["stack_frame_variables"])
        self.assertFalse(DATA_COLLECTION["database_query_data"])
        self.assertEqual(DATA_COLLECTION["cookies"], {"mode": "off"})
        self.assertEqual(DATA_COLLECTION["url_query_params"], {"mode": "off"})
        allowed = DATA_COLLECTION["http_headers"]["request"]
        self.assertEqual(allowed["mode"], "allowlist")
        self.assertNotIn("x-shopify-hmac-sha256", allowed["terms"])
        self.assertNotIn("authorization", allowed["terms"])


class ScrubTests(SimpleTestCase):
    def test_every_string_in_the_event_is_redacted(self):
        event = {
            "message": "Failed for buyer@example.com",
            "exception": {"values": [{"type": "ShopifyAPIError", "value": "token shpat_abc"}]},
            "breadcrumbs": {"values": [{"message": "Authorization: Bearer xyz.123"}]},
            "extra": {"detail": ["client_secret=s3cret", 42]},
            "tags": {"topic": "orders/create"},
        }

        scrubbed = scrub_event(event, {})

        text = str(scrubbed)
        for secret in ("buyer@example.com", "shpat_abc", "xyz.123", "s3cret"):
            self.assertNotIn(secret, text)
        self.assertEqual(scrubbed["tags"]["topic"], "orders/create")
        self.assertEqual(scrubbed["extra"]["detail"][1], 42)


class CaptureTests(SentryTestMixin, SimpleTestCase):
    def test_captured_event_is_redacted_and_tagged_with_release(self):
        self.start_sentry()

        try:
            raise RuntimeError("Shopify rejected shpat_secret123 for jane@example.com")
        except RuntimeError as error:
            sentry_sdk.capture_exception(error)

        event = self.events()[0]
        self.assertEqual(event["environment"], "test")
        self.assertEqual(event["release"], "abc1234")
        self.assertNotIn("shpat_secret123", str(event))
        self.assertNotIn("jane@example.com", str(event))

    def test_error_logs_do_not_create_events(self):
        self.start_sentry()

        import logging

        logging.getLogger("apps.shopify").error("Webhook event failed, retry scheduled")

        self.assertEqual(self.events(), [])


class WorkerReportingTests(SentryTestMixin, TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="S", domain="sentry.myshopify.com")

    def make_event(self, **fields):
        return ShopifyWebhookEvent.objects.create(
            shop=self.shop, webhook_id=f"wh-{ShopifyWebhookEvent.objects.count()}",
            topic="orders/create", shop_domain=self.shop.domain, payload={}, **fields,
        )

    def run_worker(self):
        call_command("process_shopify_webhooks", stdout=StringIO())

    def test_dead_event_is_reported_with_its_context(self):
        self.start_sentry()
        event = self.make_event()

        with patch(WORKER, side_effect=NotImplementedError("cannot handle this")):
            self.run_worker()

        event.refresh_from_db()
        self.assertEqual(event.status, WebhookEventStatus.DEAD)
        reported = self.events()[0]
        self.assertEqual(reported["tags"]["topic"], "orders/create")
        self.assertEqual(str(reported["tags"]["shop_id"]), str(self.shop.pk))
        self.assertEqual(str(reported["tags"]["event_id"]), str(event.pk))
        self.assertEqual(str(reported["tags"]["attempt"]), "1")
        self.assertEqual(reported["tags"]["correlation_id"], str(event.correlation_id))

    def test_retried_event_is_not_reported(self):
        self.start_sentry()
        self.make_event()

        with patch(WORKER, side_effect=RuntimeError("temporary")):
            self.run_worker()

        self.assertEqual(self.events(), [])

    def test_event_out_of_attempts_is_reported(self):
        self.start_sentry()
        self.make_event(status=WebhookEventStatus.RETRY, attempts=4,
                        next_attempt_at="2000-01-01T00:00:00Z")

        with patch(WORKER, side_effect=RuntimeError("still failing")):
            self.run_worker()

        self.assertEqual(len(self.events()), 1)


class RequestIdTagTests(SimpleTestCase):
    def test_request_id_is_set_as_a_sentry_tag(self):
        from django.http import HttpResponse
        from django.test import RequestFactory

        from apps.common.middleware import RequestIdMiddleware

        with patch("apps.common.middleware.sentry_sdk.set_tag") as set_tag:
            response = RequestIdMiddleware(lambda request: HttpResponse())(
                RequestFactory().get("/")
            )

        set_tag.assert_called_once_with("request_id", response["X-Request-ID"])


class SentryTestCommandTests(SentryTestMixin, SimpleTestCase):
    def test_sends_a_test_event(self):
        self.start_sentry()
        out = StringIO()

        call_command("sentry_test", stdout=out)

        self.assertEqual(self.events()[0]["exception"]["values"][0]["type"], "SentryTestError")
        self.assertIn("environment=test", out.getvalue())

    def test_fails_clearly_without_a_dsn(self):
        from django.core.management.base import CommandError

        sentry_sdk.init(dsn=None)
        with self.assertRaisesMessage(CommandError, "SENTRY_DSN"):
            call_command("sentry_test", stdout=StringIO())
