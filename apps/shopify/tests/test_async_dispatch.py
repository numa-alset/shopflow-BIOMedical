"""Asynchronous webhook processing with Celery (V2-15).

Celery runs eagerly in tests (no Redis). The database row is the outbox: the
receiver sends a message after commit, the task claims before it works, retries
follow V2-13's next_attempt_at, and the sweeper re-sends what lost its message.
"""

import base64
import hashlib
import hmac
import json
import time
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.db import transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from kombu.exceptions import OperationalError

from apps.shopify import tasks
from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shopify.services import webhook_events
from apps.shopify.services.webhook_dispatch import enqueue_event
from apps.shopify.webhooks.errors import NonRetryableWebhookError
from apps.shops.models import Shop
from config import celery_app

S = WebhookEventStatus
HANDLER = "apps.shopify.services.webhook_worker.process_webhook_event"
WORKER_ENQUEUE = "apps.shopify.services.webhook_worker.enqueue_event"
SECRET = "shopify-test-secret"


class EventMixin:
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="async.myshopify.com")
        self._counter = 0

    def make_event(self, status=S.PENDING, received_ago=None, **fields):
        self._counter += 1
        event = ShopifyWebhookEvent.objects.create(
            shop=self.shop,
            webhook_id=f"async-{self._counter}",
            topic="orders/create",
            shop_domain=self.shop.domain,
            payload={"id": self._counter},
            status=status,
            **fields,
        )
        if received_ago is not None:
            ShopifyWebhookEvent.objects.filter(pk=event.pk).update(
                received_at=timezone.now() - received_ago
            )
        return event


# --------------------------------------------------
# claim_event
# --------------------------------------------------


@override_settings(SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS=600, SHOPIFY_WEBHOOK_MAX_ATTEMPTS=5)
class ClaimEventTests(EventMixin, TestCase):
    def test_pending_event_is_claimed_once(self):
        event = self.make_event()

        claimed = webhook_events.claim_event(event.pk)
        again = webhook_events.claim_event(event.pk)

        self.assertEqual(claimed.pk, event.pk)
        self.assertIsNone(again)
        event.refresh_from_db()
        self.assertEqual((event.status, event.attempts), (S.PROCESSING, 1))

    def test_events_that_are_not_due_are_not_claimed(self):
        cases = {
            "succeeded": self.make_event(status=S.SUCCEEDED),
            "dead": self.make_event(status=S.DEAD),
            "future retry": self.make_event(
                status=S.RETRY, next_attempt_at=timezone.now() + timedelta(minutes=5)
            ),
            "processing within its lease": self.make_event(
                status=S.PROCESSING, started_at=timezone.now(), attempts=1
            ),
        }
        for label, event in cases.items():
            with self.subTest(label):
                self.assertIsNone(webhook_events.claim_event(event.pk))

    def test_due_retry_is_claimed(self):
        event = self.make_event(status=S.RETRY, next_attempt_at=timezone.now(), attempts=2)

        self.assertEqual(webhook_events.claim_event(event.pk).attempts, 3)

    def test_processing_past_its_lease_is_reclaimed(self):
        event = self.make_event(
            status=S.PROCESSING, started_at=timezone.now() - timedelta(hours=1), attempts=1
        )

        claimed = webhook_events.claim_event(event.pk)

        self.assertEqual((claimed.status, claimed.attempts), (S.PROCESSING, 2))

    def test_abandoned_on_its_last_attempt_goes_dead(self):
        event = self.make_event(
            status=S.PROCESSING, started_at=timezone.now() - timedelta(hours=1), attempts=5
        )

        self.assertIsNone(webhook_events.claim_event(event.pk))
        event.refresh_from_db()
        self.assertEqual(event.status, S.DEAD)

    def test_unknown_event(self):
        self.assertIsNone(webhook_events.claim_event(999999))


# --------------------------------------------------
# The task
# --------------------------------------------------


class ProcessTaskTests(EventMixin, TestCase):
    @patch(HANDLER)
    def test_duplicate_messages_are_harmless(self, handler):
        event = self.make_event()

        first = tasks.process_webhook_event_task.delay(event.pk).get()
        second = tasks.process_webhook_event_task.delay(event.pk).get()

        self.assertEqual((first, second), ("succeeded", "skipped"))
        handler.assert_called_once()
        event.refresh_from_db()
        self.assertEqual(event.status, S.SUCCEEDED)

    @patch(WORKER_ENQUEUE)
    @patch(HANDLER, side_effect=RuntimeError("Shopify timeout"))
    def test_retry_is_scheduled_for_next_attempt_at(self, handler, enqueue):
        event = self.make_event()

        with self.captureOnCommitCallbacks(execute=True):
            outcome = tasks.process_webhook_event_task(event.pk)

        event.refresh_from_db()
        self.assertEqual(outcome, "retry")
        self.assertEqual(event.status, S.RETRY)
        enqueue.assert_called_once_with(event.pk, eta=event.next_attempt_at)

    @patch(WORKER_ENQUEUE)
    @patch(HANDLER, side_effect=NonRetryableWebhookError("bad payload"))
    def test_dead_event_schedules_nothing(self, handler, enqueue):
        event = self.make_event()

        with self.captureOnCommitCallbacks(execute=True):
            outcome = tasks.process_webhook_event_task(event.pk)

        self.assertEqual(outcome, "dead")
        enqueue.assert_not_called()

    @patch(HANDLER)
    def test_early_retry_alarm_does_nothing(self, handler):
        # Clocks differ a little: an alarm that rings before next_attempt_at claims
        # nothing, and the sweeper picks the event up once it is due.
        soon = timezone.now() + timedelta(seconds=30)
        event = self.make_event(status=S.RETRY, next_attempt_at=soon)

        self.assertEqual(tasks.process_webhook_event_task(event.pk), "skipped")
        handler.assert_not_called()


# --------------------------------------------------
# Sending
# --------------------------------------------------


class EnqueueTests(TestCase):
    @patch("apps.shopify.tasks.process_webhook_event_task.apply_async")
    def test_sends_without_publish_retries(self, apply_async):
        self.assertTrue(enqueue_event(42))

        apply_async.assert_called_once_with((42,), eta=None, retry=False)

    @patch(
        "apps.shopify.tasks.process_webhook_event_task.apply_async",
        side_effect=OperationalError("Connection refused"),
    )
    def test_broker_down_is_not_an_error(self, apply_async):
        self.assertFalse(enqueue_event(42))


@override_settings(SHOPIFY_CLIENT_SECRET=SECRET)
class ReceiverTests(TestCase):
    def setUp(self):
        self.url = reverse("shopify-webhook-receiver")
        self.shop = Shop.objects.create(name="Shop", domain="receiver-async.myshopify.com")
        self.body = json.dumps({"id": 1}).encode()

    def post(self, webhook_id="hook-1"):
        digest = hmac.new(SECRET.encode(), self.body, hashlib.sha256).digest()
        return self.client.post(
            self.url,
            self.body,
            content_type="application/json",
            HTTP_X_SHOPIFY_HMAC_SHA256=base64.b64encode(digest).decode(),
            HTTP_X_SHOPIFY_TOPIC="orders/create",
            HTTP_X_SHOPIFY_SHOP_DOMAIN=self.shop.domain,
            HTTP_X_SHOPIFY_WEBHOOK_ID=webhook_id,
        )

    @patch("apps.shopify.views.enqueue_event")
    def test_message_is_sent_after_commit(self, enqueue):
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            response = self.post()
            enqueue.assert_not_called()  # not before the row is committed

        for callback in callbacks:
            callback()

        self.assertEqual(response.status_code, 200)
        event = ShopifyWebhookEvent.objects.get()
        enqueue.assert_called_once_with(event.pk)

    @patch("apps.shopify.views.enqueue_event")
    def test_no_message_when_the_transaction_rolls_back(self, enqueue):
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with self.assertRaises(RuntimeError):
                with transaction.atomic():
                    self.post()
                    raise RuntimeError("rolled back after the receiver ran")

        self.assertEqual(callbacks, [])
        enqueue.assert_not_called()

    @patch("apps.shopify.views.enqueue_event")
    def test_duplicate_delivery_sends_no_second_message(self, enqueue):
        with self.captureOnCommitCallbacks(execute=True):
            self.post(webhook_id="same")
            self.post(webhook_id="same")

        enqueue.assert_called_once()

    @patch(
        "apps.shopify.tasks.process_webhook_event_task.apply_async",
        side_effect=OperationalError("Connection refused"),
    )
    def test_broker_down_still_answers_200_and_keeps_the_event(self, apply_async):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.post()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(ShopifyWebhookEvent.objects.get().status, S.PENDING)
        apply_async.assert_called_once()

    @patch("apps.shopify.views.enqueue_event")
    @patch("requests.post")
    def test_receiver_is_fast_and_never_calls_shopify(self, requests_post, enqueue):
        started = time.monotonic()
        with self.captureOnCommitCallbacks(execute=True):
            response = self.post()
        elapsed = time.monotonic() - started

        self.assertEqual(response.status_code, 200)
        self.assertLess(elapsed, 0.5)
        requests_post.assert_not_called()

    @patch(HANDLER)
    def test_end_to_end_the_event_is_processed_by_the_task(self, handler):
        # Eager mode: the message runs the real task right away, as a worker would.
        with self.captureOnCommitCallbacks(execute=True):
            self.post()

        handler.assert_called_once()
        self.assertEqual(ShopifyWebhookEvent.objects.get().status, S.SUCCEEDED)


# --------------------------------------------------
# Sweeper
# --------------------------------------------------


@override_settings(SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS=600)
class SweeperTests(EventMixin, TestCase):
    def test_due_event_ids(self):
        now = timezone.now()
        included = [
            self.make_event(received_ago=timedelta(minutes=5)),  # pending, message lost
            self.make_event(status=S.RETRY, next_attempt_at=now - timedelta(minutes=2)),
            self.make_event(  # worker died mid-task
                status=S.PROCESSING, started_at=now - timedelta(hours=1), attempts=1
            ),
        ]
        self.make_event(received_ago=timedelta(seconds=10))  # its own message is on the way
        self.make_event(status=S.RETRY, next_attempt_at=now - timedelta(seconds=10))
        self.make_event(status=S.RETRY, next_attempt_at=now + timedelta(minutes=5))
        self.make_event(status=S.PROCESSING, started_at=now, attempts=1)
        self.make_event(status=S.SUCCEEDED, received_ago=timedelta(hours=1))
        self.make_event(status=S.DEAD, received_ago=timedelta(hours=1))

        ids = webhook_events.due_event_ids(now=now)

        self.assertEqual(sorted(ids), sorted(event.pk for event in included))

    def test_limit(self):
        for _ in range(3):
            self.make_event(received_ago=timedelta(minutes=5))

        self.assertEqual(len(webhook_events.due_event_ids(limit=2)), 2)

    @patch("apps.shopify.tasks.enqueue_event")
    def test_sweeper_resends_each_stuck_event(self, enqueue):
        stuck = [self.make_event(received_ago=timedelta(minutes=5)) for _ in range(2)]
        self.make_event()  # just arrived

        sent = tasks.requeue_due_events()

        self.assertEqual(sent, 2)
        self.assertEqual(
            sorted(call.args[0] for call in enqueue.call_args_list), sorted(e.pk for e in stuck)
        )

    @patch(HANDLER)
    def test_stuck_event_gets_processed(self, handler):
        event = self.make_event(received_ago=timedelta(minutes=5))

        tasks.requeue_due_events()  # eager: the re-sent message runs the task

        event.refresh_from_db()
        self.assertEqual(event.status, S.SUCCEEDED)

    def test_sweeper_runs_every_minute_on_the_default_queue(self):
        entry = settings.CELERY_BEAT_SCHEDULE["webhook-sweeper"]
        self.assertEqual(entry["task"], "shopify.requeue_due_events")
        self.assertEqual(entry["schedule"], 60.0)
        queue = celery_app.amqp.router.route({}, "shopify.requeue_due_events")["queue"].name
        self.assertEqual(queue, "default")


class ReplayTests(EventMixin, TestCase):
    @patch("apps.shopify.services.webhook_dispatch.enqueue_event")
    def test_replayed_dead_event_is_sent_right_away(self, enqueue):
        event = self.make_event(status=S.DEAD, attempts=5)

        with self.captureOnCommitCallbacks(execute=True):
            webhook_events.requeue(event)

        enqueue.assert_called_once_with(event.pk)
