"""Retry policy, dead-lettering and replay (V2-13)."""

from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shopify.services import retry_policy, webhook_events
from apps.shopify.webhooks.handlers import (
    NonRetryableWebhookError,
    ShopifyWebhookProcessingError,
    process_webhook_event,
)
from apps.shops.models import Shop

S = WebhookEventStatus
WORKER = "apps.shopify.management.commands.process_shopify_webhooks.process_webhook_event"
POLICY = dict(
    SHOPIFY_WEBHOOK_MAX_ATTEMPTS=5,
    SHOPIFY_WEBHOOK_RETRY_BASE_SECONDS=30,
    SHOPIFY_WEBHOOK_RETRY_MAX_SECONDS=3600,
)


class EventMixin:
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="retry.myshopify.com")
        self._counter = 0

    def make_event(self, status=S.PENDING, topic="orders/create", **fields):
        self._counter += 1
        return ShopifyWebhookEvent.objects.create(
            shop=self.shop,
            webhook_id=f"wh-{self._counter}",
            topic=topic,
            shop_domain=self.shop.domain,
            payload={"id": self._counter},
            status=status,
            **fields,
        )

    def run_worker(self):
        call_command("process_shopify_webhooks", stdout=StringIO())


@override_settings(**POLICY)
class RetryDelayTests(TestCase):
    def test_delay_doubles_per_attempt_up_to_the_cap(self):
        # Jitter fixed at its maximum so the full delay is visible.
        with patch("apps.shopify.services.retry_policy.random.uniform", side_effect=lambda a, b: b):
            delays = [retry_policy.retry_delay(attempt) for attempt in range(1, 10)]

        self.assertEqual(delays[:5], [30, 60, 120, 240, 480])
        self.assertEqual(max(delays), 3600)

    def test_jitter_keeps_delay_between_half_and_full(self):
        for attempt in range(1, 8):
            full = min(30 * 2 ** (attempt - 1), 3600)
            for _ in range(20):
                delay = retry_policy.retry_delay(attempt)
                self.assertGreaterEqual(delay, full / 2)
                self.assertLessEqual(delay, full)


class RetryableClassificationTests(TestCase):
    def test_classification(self):
        cases = {
            NonRetryableWebhookError("bad"): False,
            NotImplementedError("later"): False,
            ValidationError("bad payload"): False,
            RuntimeError("Shopify timed out"): True,
            ShopifyWebhookProcessingError("transient"): True,
        }
        for error, expected in cases.items():
            with self.subTest(error=type(error).__name__):
                self.assertIs(retry_policy.is_retryable(error), expected)

    def test_wrapped_cause_is_classified(self):
        try:
            try:
                raise ValidationError("bad payload")
            except ValidationError as cause:
                raise ShopifyWebhookProcessingError("Event 1 failed") from cause
        except ShopifyWebhookProcessingError as wrapped:
            self.assertFalse(retry_policy.is_retryable(wrapped))


@override_settings(**POLICY)
class WorkerRetryTests(EventMixin, TestCase):
    def test_failure_schedules_backoff_retry(self):
        event = self.make_event()
        before = timezone.now()

        with patch(WORKER, side_effect=RuntimeError("Shopify is down")), patch(
            "apps.shopify.services.retry_policy.random.uniform", side_effect=lambda a, b: b
        ):
            self.run_worker()

        event.refresh_from_db()
        self.assertEqual(event.status, S.RETRY)
        self.assertEqual(event.attempts, 1)
        self.assertGreaterEqual(event.next_attempt_at, before + timedelta(seconds=30))
        self.assertLess(event.next_attempt_at, before + timedelta(seconds=35))

    def test_event_is_dead_after_the_last_attempt(self):
        event = self.make_event(status=S.RETRY, attempts=4, next_attempt_at=timezone.now())

        with patch(WORKER, side_effect=RuntimeError("still down")):
            self.run_worker()

        event.refresh_from_db()
        self.assertEqual(event.status, S.DEAD)
        self.assertEqual(event.attempts, 5)
        self.assertIsNone(event.next_attempt_at)
        self.assertIn("still down", event.last_error)

    def test_non_retryable_error_goes_straight_to_dead(self):
        event = self.make_event()

        with patch(WORKER, side_effect=NotImplementedError("not supported yet")):
            self.run_worker()

        event.refresh_from_db()
        self.assertEqual(event.status, S.DEAD)
        self.assertEqual(event.attempts, 1)

    def test_unsupported_topic_goes_straight_to_dead(self):
        event = self.make_event(topic="carts/create")

        self.run_worker()

        event.refresh_from_db()
        self.assertEqual(event.status, S.DEAD)

    def test_inactive_shop_goes_straight_to_dead(self):
        self.shop.is_active = False
        self.shop.save()
        event = self.make_event()

        self.run_worker()

        event.refresh_from_db()
        self.assertEqual(event.status, S.DEAD)

    def test_dead_events_are_never_picked_up(self):
        self.make_event(status=S.DEAD)

        with patch(WORKER) as process:
            self.run_worker()

        process.assert_not_called()


@override_settings(SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS=600, **POLICY)
class AbandonedEventTests(EventMixin, TestCase):
    def test_abandoned_event_with_attempts_left_is_reclaimed(self):
        event = self.make_event(
            status=S.PROCESSING, attempts=2, started_at=timezone.now() - timedelta(hours=1)
        )

        claimed = webhook_events.claim_due_events(limit=10)

        self.assertEqual([e.pk for e in claimed], [event.pk])

    def test_abandoned_event_without_attempts_left_goes_to_dead(self):
        # A worker that crashes on this event every time must not loop forever.
        event = self.make_event(
            status=S.PROCESSING, attempts=5, started_at=timezone.now() - timedelta(hours=1)
        )

        claimed = webhook_events.claim_due_events(limit=10)

        event.refresh_from_db()
        self.assertEqual(claimed, [])
        self.assertEqual(event.status, S.DEAD)
        self.assertIn("abandoned", event.last_error.lower())


class ErrorRedactionTests(EventMixin, TestCase):
    def test_tokens_are_removed_from_stored_errors(self):
        event = self.make_event(status=S.PROCESSING)
        error = (
            "401 for X-Shopify-Access-Token: shpat_abc123DEF456 "
            "Authorization: Bearer eyJhbGciOi.payload.sig access_token=shpca_zz99"
        )

        webhook_events.mark_dead(event, error=error)

        event.refresh_from_db()
        for secret in ("shpat_abc123DEF456", "eyJhbGciOi.payload.sig", "shpca_zz99"):
            self.assertNotIn(secret, event.last_error)
        self.assertIn("[redacted]", event.last_error)
        self.assertIn("401", event.last_error)


class ReplayCommandTests(EventMixin, TestCase):
    def replay(self, *args):
        out = StringIO()
        call_command("replay_webhook_events", *args, stdout=out)
        return out.getvalue()

    def test_replay_single_dead_event(self):
        event = self.make_event(status=S.DEAD, attempts=5, last_error="boom")

        self.replay("--id", str(event.pk))

        event.refresh_from_db()
        self.assertEqual(event.status, S.PENDING)
        self.assertEqual(event.attempts, 0)

    def test_replay_all_dead_events_for_a_topic(self):
        orders = [self.make_event(status=S.DEAD) for _ in range(2)]
        other = self.make_event(status=S.DEAD, topic="products/update")

        output = self.replay("--all-dead", "--topic", "orders/create")

        for event in orders:
            event.refresh_from_db()
            self.assertEqual(event.status, S.PENDING)
        other.refresh_from_db()
        self.assertEqual(other.status, S.DEAD)
        self.assertIn("2", output)

    def test_dry_run_changes_nothing(self):
        event = self.make_event(status=S.DEAD)

        output = self.replay("--all-dead", "--dry-run")

        event.refresh_from_db()
        self.assertEqual(event.status, S.DEAD)
        self.assertIn("dry run", output.lower())

    def test_only_dead_events_are_replayed(self):
        event = self.make_event(status=S.SUCCEEDED)

        with self.assertRaises(CommandError):
            self.replay("--id", str(event.pk))

        event.refresh_from_db()
        self.assertEqual(event.status, S.SUCCEEDED)

    def test_a_filter_or_id_is_required(self):
        with self.assertRaises(CommandError):
            self.replay()


class ReplayAdminActionTests(EventMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("admin:shopify_shopifywebhookevent_changelist")

    def staff_user(self, *permissions):
        user = get_user_model().objects.create_user("staff", "s@example.com", "pw", is_staff=True)
        user.user_permissions.add(
            *Permission.objects.filter(
                content_type__app_label="shopify", codename__in=permissions
            )
        )
        self.client.force_login(user)
        return user

    def post_action(self, *events):
        return self.client.post(
            self.url,
            {"action": "replay_dead_events", "_selected_action": [e.pk for e in events]},
        )

    def test_user_with_replay_permission_can_replay(self):
        self.staff_user("view_shopifywebhookevent", "replay_shopifywebhookevent")
        dead = self.make_event(status=S.DEAD)
        succeeded = self.make_event(status=S.SUCCEEDED)

        self.post_action(dead, succeeded)

        dead.refresh_from_db()
        succeeded.refresh_from_db()
        self.assertEqual(dead.status, S.PENDING)
        self.assertEqual(succeeded.status, S.SUCCEEDED)  # non-dead selections are skipped

    def test_user_without_replay_permission_cannot_replay(self):
        self.staff_user("view_shopifywebhookevent")
        dead = self.make_event(status=S.DEAD)

        self.post_action(dead)

        dead.refresh_from_db()
        self.assertEqual(dead.status, S.DEAD)


class ProcessWebhookEventErrorTypeTests(EventMixin, TestCase):
    def test_non_retryable_failures_keep_their_type_when_wrapped(self):
        event = self.make_event(topic="carts/create")

        with self.assertRaises(NonRetryableWebhookError):
            process_webhook_event(event)
