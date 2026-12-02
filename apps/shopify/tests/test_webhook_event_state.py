"""Webhook event lifecycle (V2-11)."""

import uuid
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shopify.services import webhook_events
from apps.shopify.services.webhook_events import (
    InvalidTransition,
    StaleEventState,
)
from apps.shops.models import Shop

S = WebhookEventStatus


class WebhookEventTestMixin:
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="state.myshopify.com")
        self._counter = 0

    def make_event(self, status=S.PENDING, **fields):
        self._counter += 1
        return ShopifyWebhookEvent.objects.create(
            shop=self.shop,
            webhook_id=f"wh-{self._counter}",
            topic="orders/create",
            shop_domain=self.shop.domain,
            payload={"id": self._counter},
            status=status,
            **fields,
        )


class WebhookEventDefaultsTests(WebhookEventTestMixin, TestCase):
    def test_new_event_is_pending_with_a_correlation_id(self):
        event = self.make_event()

        self.assertEqual(event.status, S.PENDING)
        self.assertEqual(event.attempts, 0)
        self.assertIsNone(event.next_attempt_at)
        self.assertIsInstance(event.correlation_id, uuid.UUID)
        self.assertNotEqual(event.correlation_id, self.make_event().correlation_id)


class WebhookEventTransitionTests(WebhookEventTestMixin, TestCase):
    def test_pending_to_processing_counts_an_attempt(self):
        event = self.make_event()

        webhook_events.mark_processing(event)

        event.refresh_from_db()
        self.assertEqual(event.status, S.PROCESSING)
        self.assertEqual(event.attempts, 1)
        self.assertIsNotNone(event.started_at)

    def test_retry_to_processing_counts_another_attempt(self):
        event = self.make_event(status=S.RETRY, attempts=2)

        webhook_events.mark_processing(event)

        event.refresh_from_db()
        self.assertEqual(event.status, S.PROCESSING)
        self.assertEqual(event.attempts, 3)

    def test_processing_to_succeeded_clears_retry_state(self):
        event = self.make_event(
            status=S.PROCESSING,
            last_error="earlier failure",
            next_attempt_at=timezone.now(),
        )

        webhook_events.mark_succeeded(event)

        event.refresh_from_db()
        self.assertEqual(event.status, S.SUCCEEDED)
        self.assertIsNotNone(event.processed_at)
        self.assertEqual(event.last_error, "")
        self.assertIsNone(event.next_attempt_at)

    def test_processing_to_retry_schedules_next_attempt(self):
        event = self.make_event(status=S.PROCESSING)
        retry_at = timezone.now() + timedelta(minutes=5)

        webhook_events.mark_retry(event, error="Shopify timed out", retry_at=retry_at)

        event.refresh_from_db()
        self.assertEqual(event.status, S.RETRY)
        self.assertEqual(event.next_attempt_at, retry_at)
        self.assertEqual(event.last_error, "Shopify timed out")

    def test_processing_to_dead_records_the_error(self):
        event = self.make_event(status=S.PROCESSING, next_attempt_at=timezone.now())

        webhook_events.mark_dead(event, error="Unsupported topic")

        event.refresh_from_db()
        self.assertEqual(event.status, S.DEAD)
        self.assertEqual(event.last_error, "Unsupported topic")
        self.assertIsNone(event.next_attempt_at)

    def test_requeue_moves_a_dead_event_back_to_pending(self):
        event = self.make_event(status=S.DEAD, attempts=5, last_error="boom")

        webhook_events.requeue(event)

        event.refresh_from_db()
        self.assertEqual(event.status, S.PENDING)
        self.assertEqual(event.attempts, 0)
        self.assertIsNone(event.next_attempt_at)
        self.assertEqual(event.last_error, "boom")  # kept for context until it succeeds

    def test_in_memory_instance_is_updated(self):
        event = self.make_event()

        webhook_events.mark_processing(event)

        self.assertEqual(event.status, S.PROCESSING)
        self.assertEqual(event.attempts, 1)

    def test_invalid_transitions_are_rejected(self):
        retry_at = timezone.now()
        actions = {
            "processing": lambda e: webhook_events.mark_processing(e),
            "succeeded": lambda e: webhook_events.mark_succeeded(e),
            "retry": lambda e: webhook_events.mark_retry(e, error="x", retry_at=retry_at),
            "dead": lambda e: webhook_events.mark_dead(e, error="x"),
            "requeue": lambda e: webhook_events.requeue(e),
        }
        invalid = {
            S.PENDING: ["succeeded", "retry", "dead", "requeue"],
            S.PROCESSING: ["processing", "requeue"],
            S.RETRY: ["succeeded", "retry", "dead", "requeue"],
            S.SUCCEEDED: ["processing", "succeeded", "retry", "dead", "requeue"],
            S.DEAD: ["processing", "succeeded", "retry", "dead"],
        }
        for start, names in invalid.items():
            for name in names:
                with self.subTest(start=start, action=name):
                    event = self.make_event(status=start)
                    with self.assertRaises(InvalidTransition):
                        actions[name](event)
                    event.refresh_from_db()
                    self.assertEqual(event.status, start)

    def test_concurrent_change_is_detected_instead_of_overwritten(self):
        event = self.make_event()
        other_worker_copy = ShopifyWebhookEvent.objects.get(pk=event.pk)

        webhook_events.mark_processing(event)

        with self.assertRaises(StaleEventState):
            webhook_events.mark_processing(other_worker_copy)
        event.refresh_from_db()
        self.assertEqual(event.attempts, 1)

    def test_long_errors_are_truncated(self):
        event = self.make_event(status=S.PROCESSING)

        webhook_events.mark_dead(event, error="x" * 10_000)

        event.refresh_from_db()
        self.assertLessEqual(len(event.last_error), webhook_events.MAX_ERROR_LENGTH)


class DueEventsTests(WebhookEventTestMixin, TestCase):
    def test_only_pending_and_due_retries_are_returned_oldest_first(self):
        now = timezone.now()
        pending = self.make_event()
        due_retry = self.make_event(status=S.RETRY, next_attempt_at=now - timedelta(seconds=1))
        self.make_event(status=S.RETRY, next_attempt_at=now + timedelta(minutes=1))
        self.make_event(status=S.PROCESSING)
        self.make_event(status=S.SUCCEEDED)
        self.make_event(status=S.DEAD)

        due = list(webhook_events.due_events(now=now, limit=10))

        self.assertEqual(due, [pending, due_retry])

    def test_limit_is_respected(self):
        for _ in range(3):
            self.make_event()

        self.assertEqual(len(webhook_events.due_events(limit=2)), 2)


@override_settings(SHOPIFY_WEBHOOK_RETRY_BASE_SECONDS=120)
class ProcessWebhooksCommandTests(WebhookEventTestMixin, TestCase):
    def run_worker(self):
        call_command("process_shopify_webhooks", stdout=StringIO())

    @patch("apps.shopify.management.commands.process_shopify_webhooks.process_webhook_event")
    def test_successful_event_is_marked_succeeded(self, process):
        event = self.make_event()

        self.run_worker()

        event.refresh_from_db()
        process.assert_called_once()
        self.assertEqual(event.status, S.SUCCEEDED)
        self.assertEqual(event.attempts, 1)

    @patch("apps.shopify.management.commands.process_shopify_webhooks.process_webhook_event")
    def test_failed_event_is_scheduled_for_retry_not_retried_immediately(self, process):
        process.side_effect = RuntimeError("Shopify is down")
        event = self.make_event()
        before = timezone.now()

        self.run_worker()
        self.run_worker()  # not due yet, so not picked up again

        event.refresh_from_db()
        self.assertEqual(process.call_count, 1)
        self.assertEqual(event.status, S.RETRY)
        self.assertEqual(event.last_error, "Shopify is down")
        # First retry waits between half and the full base delay (jitter).
        self.assertGreaterEqual(event.next_attempt_at, before + timedelta(seconds=60))

    @patch("apps.shopify.management.commands.process_shopify_webhooks.process_webhook_event")
    def test_finished_events_are_not_processed_again(self, process):
        self.make_event(status=S.SUCCEEDED)
        self.make_event(status=S.DEAD)

        self.run_worker()

        process.assert_not_called()


class WebhookEventAdminTests(WebhookEventTestMixin, TestCase):
    def setUp(self):
        super().setUp()
        admin_user = get_user_model().objects.create_superuser("admin", "a@example.com", "pw")
        self.client.force_login(admin_user)

    def test_events_are_listed_and_filterable_by_status(self):
        self.make_event(status=S.DEAD, last_error="boom")
        self.make_event(status=S.SUCCEEDED)

        url = reverse("admin:shopify_shopifywebhookevent_changelist")
        response = self.client.get(url, {"status__exact": "dead"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["cl"].result_count, 1)

    def test_event_detail_is_read_only(self):
        event = self.make_event()
        url = reverse("admin:shopify_shopifywebhookevent_change", args=[event.pk])

        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.post(url, {"status": "succeeded"})

        event.refresh_from_db()
        self.assertEqual(event.status, S.PENDING)
