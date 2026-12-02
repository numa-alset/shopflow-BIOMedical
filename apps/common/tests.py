"""Structured logging, request IDs and redaction (V2-17)."""

import io
import json
import logging
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase

from apps.common.log_context import bind_log_context, get_log_context
from apps.common.logging import ConsoleFormatter, ContextFilter, JsonFormatter
from apps.common.middleware import RequestIdMiddleware
from apps.common.redaction import redact
from apps.shopify.models import ShopifyWebhookEvent
from apps.shops.models import Shop


def capture(logger_name, formatter=None):
    """Attach a handler that behaves like the production one; return its stream."""
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.addFilter(ContextFilter())
    handler.setFormatter(formatter or JsonFormatter())
    logger = logging.getLogger(logger_name)
    logger.addHandler(handler)
    previous_level = logger.level
    logger.setLevel(logging.INFO)

    def cleanup():
        logger.removeHandler(handler)
        logger.setLevel(previous_level)

    return stream, cleanup


def json_lines(stream):
    return [json.loads(line) for line in stream.getvalue().splitlines() if line.strip()]


class RedactionTests(SimpleTestCase):
    def test_secrets_and_customer_emails_are_removed(self):
        text = (
            "X-Shopify-Access-Token: shpat_abc123 "
            "Authorization: Bearer eyJ.a.b "
            "client_secret=s3cr3t password: 'hunter2' "
            "customer jane.doe+shop@example.co.uk ordered"
        )

        result = redact(text)

        secrets = ("shpat_abc123", "eyJ.a.b", "s3cr3t", "hunter2", "jane.doe+shop@example.co.uk")
        for secret in secrets:
            self.assertNotIn(secret, result)
        self.assertIn("[email]", result)
        self.assertIn("customer", result)

    def test_plain_text_is_unchanged(self):
        self.assertEqual(redact("Order 1001 synced in 120ms"), "Order 1001 synced in 120ms")


class LogContextTests(SimpleTestCase):
    def test_context_is_bound_and_restored(self):
        with bind_log_context(request_id="r1"):
            with bind_log_context(topic="orders/create"):
                self.assertEqual(get_log_context(), {"request_id": "r1", "topic": "orders/create"})
            self.assertEqual(get_log_context(), {"request_id": "r1"})
        self.assertEqual(get_log_context(), {})


class FormatterTests(SimpleTestCase):
    def test_json_line_has_standard_fields_context_and_extras(self):
        stream, cleanup = capture("tests.json")
        self.addCleanup(cleanup)

        with bind_log_context(request_id="req-1", shop_id=7):
            logging.getLogger("tests.json").info("Synced %s", "order", extra={"duration_ms": 12})

        line = json_lines(stream)[0]
        self.assertEqual(line["message"], "Synced order")
        self.assertEqual(line["level"], "INFO")
        self.assertEqual(line["logger"], "tests.json")
        self.assertEqual(line["request_id"], "req-1")
        self.assertEqual(line["shop_id"], 7)
        self.assertEqual(line["duration_ms"], 12)
        self.assertIn("timestamp", line)

    def test_json_redacts_message_extras_and_tracebacks(self):
        stream, cleanup = capture("tests.redact")
        self.addCleanup(cleanup)

        try:
            raise RuntimeError("token shpat_leak in exception")
        except RuntimeError:
            logging.getLogger("tests.redact").exception(
                "Failed for buyer@example.com", extra={"detail": "access_token=shpat_x"}
            )

        raw = stream.getvalue()
        self.assertNotIn("shpat_leak", raw)
        self.assertNotIn("shpat_x", raw)
        self.assertNotIn("buyer@example.com", raw)
        self.assertIn("RuntimeError", json_lines(stream)[0]["exception"])

    def test_console_format_is_readable_with_context(self):
        stream, cleanup = capture("tests.console", ConsoleFormatter())
        self.addCleanup(cleanup)

        with bind_log_context(request_id="req-9"):
            logging.getLogger("tests.console").warning("Slow call to x@example.com")

        output = stream.getvalue()
        self.assertIn("WARNING tests.console: Slow call to [email]", output)
        self.assertIn("request_id=req-9", output)


class RequestIdMiddlewareTests(SimpleTestCase):
    def run_request(self, **headers):
        seen = {}

        def view(request):
            seen["context"] = get_log_context()
            seen["request_id"] = request.request_id
            return HttpResponse("ok")

        response = RequestIdMiddleware(view)(RequestFactory().get("/api/x/", **headers))
        return response, seen

    def test_generates_an_id_and_returns_it(self):
        response, seen = self.run_request()

        self.assertTrue(response["X-Request-ID"])
        self.assertEqual(seen["request_id"], response["X-Request-ID"])
        self.assertEqual(seen["context"]["request_id"], response["X-Request-ID"])

    def test_valid_incoming_id_is_kept(self):
        response, _ = self.run_request(HTTP_X_REQUEST_ID="lb-1234.abc_DEF")

        self.assertEqual(response["X-Request-ID"], "lb-1234.abc_DEF")

    def test_malformed_incoming_id_is_replaced(self):
        for bad in ("evil\nInjected: header", "x" * 200, "with space"):
            with self.subTest(bad=bad):
                response, _ = self.run_request(HTTP_X_REQUEST_ID=bad)
                self.assertNotEqual(response["X-Request-ID"], bad)

    def test_context_is_cleared_after_the_request(self):
        self.run_request()

        self.assertEqual(get_log_context(), {})

    def test_each_request_is_logged_with_status_and_duration(self):
        stream, cleanup = capture("apps.common.middleware")
        self.addCleanup(cleanup)

        response, _ = self.run_request()

        line = json_lines(stream)[0]
        self.assertEqual(line["status"], 200)
        self.assertEqual(line["method"], "GET")
        self.assertEqual(line["path"], "/api/x/")
        self.assertIn("duration_ms", line)
        self.assertEqual(line["request_id"], response["X-Request-ID"])


class WorkerLogContextTests(TestCase):
    WORKER = "apps.shopify.management.commands.process_shopify_webhooks.process_webhook_event"

    def setUp(self):
        self.shop = Shop.objects.create(name="S", domain="logs.myshopify.com")
        self.event = ShopifyWebhookEvent.objects.create(
            shop=self.shop, webhook_id="wh-log", topic="orders/create",
            shop_domain=self.shop.domain, payload={},
        )

    def test_worker_lines_carry_event_context_and_outcome(self):
        stream, cleanup = capture("apps.shopify")
        self.addCleanup(cleanup)

        handler_lines = []

        def handler(event):
            logging.getLogger("apps.shopify.webhooks.handlers").info("inside handler")
            handler_lines.append(get_log_context())

        with patch(self.WORKER, side_effect=handler):
            call_command("process_shopify_webhooks", stdout=StringIO())

        lines = json_lines(stream)
        inside = next(line for line in lines if line["message"] == "inside handler")
        done = next(line for line in lines if line["message"] == "Webhook event processed")
        for line in (inside, done):
            self.assertEqual(line["event_id"], self.event.pk)
            self.assertEqual(line["shop_id"], self.shop.pk)
            self.assertEqual(line["topic"], "orders/create")
            self.assertEqual(line["attempt"], 1)
            self.assertEqual(line["correlation_id"], str(self.event.correlation_id))
        self.assertEqual(done["outcome"], "succeeded")
        self.assertIn("duration_ms", done)
        self.assertEqual(get_log_context(), {})


class DjangoRequestLogTests(SimpleTestCase):
    def test_django_request_records_get_the_request_id_and_not_the_request_object(self):
        stream, cleanup = capture("django.request")
        self.addCleanup(cleanup)
        request = RequestFactory().get("/missing/?email=a@b.co")
        request.request_id = "req-404"

        logging.getLogger("django.request").warning(
            "Not Found: %s", request.path, extra={"status_code": 404, "request": request}
        )

        line = json_lines(stream)[0]
        self.assertEqual(line["request_id"], "req-404")
        self.assertNotIn("request", line)
        self.assertEqual(line["status_code"], 404)
