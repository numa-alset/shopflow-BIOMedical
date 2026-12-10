"""Notification outbox, routing, adapters and producers (V2-18)."""

import smtplib
import time
from datetime import timedelta
from unittest.mock import patch

import requests
from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import ValidationError
from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.common.redaction import redact
from apps.inventory.models import InventoryMovement, ReconciliationRun
from apps.inventory.services import record_stock_change
from apps.notifications import services
from apps.notifications.events import Channel, EventType, Severity
from apps.notifications.models import Notification, NotificationRoute
from apps.notifications.notifiers import SlackNotifier, set_notifier
from apps.products.models import Product, ProductVariant
from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shopify.services.webhook_worker import record_failure
from apps.shops.models import Shop, ShopMembership
from apps.shops.services import check_shop_connection, uninstall_shop

S = Notification.Status
WEBHOOK_URL = "https://hooks.slack.com/services/T000/B000/secretpart"


class FakeResponse:
    def __init__(self, status_code=200, data=None):
        self.status_code = status_code
        self._data = data

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


class FakeSession:
    """Stands in for ``requests``: returns or raises the queued results in order."""

    def __init__(self, *results):
        self.results = list(results) or [FakeResponse(200)]
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append({"url": url, **kwargs})
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(result, Exception):
            raise result
        return result


@override_settings(
    SLACK_WEBHOOK_URL=WEBHOOK_URL,
    SLACK_BOT_TOKEN="",
    SLACK_CHANNEL="",
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    NOTIFICATION_EMAIL_MIN_SEVERITY="warning",
    NOTIFICATION_MAX_ATTEMPTS=3,
)
class NotificationTestCase(TestCase):
    def setUp(self):
        User = get_user_model()
        self.shop = Shop.objects.create(name="Nordlicht", domain="nordlicht.myshopify.com")
        self.other_shop = Shop.objects.create(name="Other", domain="other.myshopify.com")

        def member(username, shop, role, email, active=True):
            user = User.objects.create(username=username, email=email, is_active=active)
            ShopMembership.objects.create(user=user, shop=shop, role=role)
            return user

        member("owner", self.shop, "owner", "owner@nordlicht.test")
        member("admin", self.shop, "admin", "admin@nordlicht.test")
        member("staff", self.shop, "staff", "staff@nordlicht.test")
        member("inactive", self.shop, "admin", "gone@nordlicht.test", active=False)
        member("noemail", self.shop, "admin", "")
        member("other-admin", self.other_shop, "admin", "admin@other.test")

        self.slack = FakeSession()
        set_notifier(Channel.SLACK, SlackNotifier(session=self.slack))
        self.addCleanup(set_notifier, Channel.SLACK, None)

    def notify(self, shop=None, severity=Severity.WARNING, key="k1",
               event_type=EventType.SHOP_CONNECTION_ERROR):
        return services.notify(
            shop=shop or self.shop,
            event_type=event_type,
            severity=severity,
            title="Something happened",
            body="Details",
            dedupe_key=key,
        )

    def one(self, channel):
        return Notification.objects.get(channel=channel)


class RoutingTests(NotificationTestCase):
    def test_warning_goes_to_slack_and_email(self):
        created = self.notify(severity=Severity.WARNING)
        self.assertEqual({n.channel for n in created}, {Channel.SLACK, Channel.EMAIL})

    def test_info_skips_email_below_the_minimum_severity(self):
        created = self.notify(severity=Severity.INFO)
        self.assertEqual([n.channel for n in created], [Channel.SLACK])

    @override_settings(SLACK_WEBHOOK_URL="")
    def test_unconfigured_slack_gets_no_rows(self):
        created = self.notify()
        self.assertEqual([n.channel for n in created], [Channel.EMAIL])

    def test_shop_route_overrides_the_defaults(self):
        services.set_route(
            self.shop, EventType.SHOP_CONNECTION_ERROR,
            slack_enabled=False, email_enabled=True, email_min_severity=Severity.CRITICAL,
        )
        self.assertEqual(self.notify(severity=Severity.WARNING), [])
        created = self.notify(severity=Severity.CRITICAL, key="k2")
        self.assertEqual([n.channel for n in created], [Channel.EMAIL])

    def test_route_of_one_shop_does_not_change_another(self):
        services.set_route(
            self.shop, EventType.SHOP_CONNECTION_ERROR,
            slack_enabled=False, email_enabled=False, email_min_severity=Severity.CRITICAL,
        )
        created = self.notify(shop=self.other_shop)
        self.assertEqual(len(created), 2)

    def test_set_route_is_audited(self):
        services.set_route(
            self.shop, EventType.STOCK_ALERT_OPENED,
            slack_enabled=True, email_enabled=False, email_min_severity=Severity.WARNING,
        )
        services.set_route(
            self.shop, EventType.STOCK_ALERT_OPENED,
            slack_enabled=False, email_enabled=False, email_min_severity=Severity.WARNING,
        )
        self.assertEqual(NotificationRoute.objects.count(), 1)
        entries = AuditLog.objects.filter(action="notification_routing.changed").order_by("pk")
        self.assertEqual(entries.count(), 2)
        self.assertIsNone(entries[0].before)
        self.assertEqual(entries[1].before["slack_enabled"], True)
        self.assertEqual(entries[1].after["slack_enabled"], False)

    def test_set_route_rejects_unknown_values(self):
        with self.assertRaises(ValueError):
            services.set_route(self.shop, "nope", slack_enabled=True, email_enabled=True,
                               email_min_severity=Severity.INFO)
        with self.assertRaises(ValueError):
            services.set_route(self.shop, EventType.SHOP_UNINSTALLED, slack_enabled=True,
                               email_enabled=True, email_min_severity="loud")


class DedupeTests(NotificationTestCase):
    def test_same_key_creates_nothing_the_second_time(self):
        self.assertEqual(len(self.notify(key="same")), 2)
        self.assertEqual(self.notify(key="same"), [])
        self.assertEqual(Notification.objects.count(), 2)

    def test_message_is_sent_after_commit_only(self):
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with transaction.atomic():
                self.notify()
                self.assertEqual(self.slack.calls, [])
        self.assertEqual(len(callbacks), 2)
        self.assertEqual(self.one(Channel.SLACK).status, S.SENT)
        self.assertEqual(self.one(Channel.EMAIL).status, S.SENT)

    def test_rolled_back_change_leaves_no_notification(self):
        with self.captureOnCommitCallbacks(execute=True):
            try:
                with transaction.atomic():
                    self.notify()
                    raise RuntimeError("caller failed")
            except RuntimeError:
                pass
        self.assertFalse(Notification.objects.exists())
        self.assertEqual(self.slack.calls, [])


@patch("apps.notifications.services.enqueue_send")
class SlackSendingTests(NotificationTestCase):
    def test_sends_to_the_webhook(self, enqueue):
        self.notify()
        result = services.send(self.one(Channel.SLACK).pk)

        self.assertEqual(result, services.SENT)
        notification = self.one(Channel.SLACK)
        self.assertEqual(notification.status, S.SENT)
        self.assertEqual(notification.attempts, 1)
        self.assertIsNotNone(notification.sent_at)
        self.assertEqual(self.slack.calls[0]["url"], WEBHOOK_URL)
        self.assertIn("Something happened", self.slack.calls[0]["json"]["text"])

    def test_slack_outage_is_retried_then_sent(self, enqueue):
        self.slack.results = [FakeResponse(503), FakeResponse(200)]
        self.notify()
        notification_id = self.one(Channel.SLACK).pk

        self.assertEqual(services.send(notification_id), services.RETRY)
        notification = self.one(Channel.SLACK)
        self.assertEqual(notification.status, S.PENDING)
        self.assertEqual(notification.attempts, 1)
        self.assertGreater(notification.next_attempt_at, timezone.now())
        self.assertIn("503", notification.last_error)
        enqueue.assert_called_once()
        self.assertEqual(enqueue.call_args.kwargs["eta"], notification.next_attempt_at)

        # Not due yet: a duplicate message claims nothing.
        self.assertEqual(services.send(notification_id), services.NOT_CLAIMED)

        later = notification.next_attempt_at + timedelta(seconds=1)
        self.assertEqual(services.send(notification_id, now=later), services.SENT)
        self.assertEqual(self.one(Channel.SLACK).attempts, 2)

    def test_retries_stop_after_max_attempts(self, enqueue):
        self.slack.results = [FakeResponse(500)]
        self.notify()
        notification_id = self.one(Channel.SLACK).pk
        now = timezone.now()
        outcomes = []
        for _ in range(3):
            outcomes.append(services.send(notification_id, now=now))
            now += timedelta(days=1)
        self.assertEqual(outcomes, [services.RETRY, services.RETRY, services.FAILED])
        self.assertEqual(self.one(Channel.SLACK).status, S.FAILED)

    def test_rejected_webhook_fails_without_retry(self, enqueue):
        self.slack.results = [FakeResponse(404)]
        self.notify()
        self.assertEqual(services.send(self.one(Channel.SLACK).pk), services.FAILED)
        enqueue.assert_not_called()

    def test_timeout_is_retried_and_the_url_never_stored(self, enqueue):
        self.slack.results = [requests.ConnectionError(f"cannot reach {WEBHOOK_URL}")]
        self.notify()
        self.assertEqual(services.send(self.one(Channel.SLACK).pk), services.RETRY)
        self.assertNotIn("secretpart", self.one(Channel.SLACK).last_error)

    @override_settings(SLACK_BOT_TOKEN="xoxb-123-secret", SLACK_CHANNEL="#ops")
    def test_bot_token_posts_to_the_api(self, enqueue):
        self.slack.results = [FakeResponse(200, {"ok": True})]
        self.notify()
        services.send(self.one(Channel.SLACK).pk)
        call = self.slack.calls[0]
        self.assertEqual(call["url"], "https://slack.com/api/chat.postMessage")
        self.assertEqual(call["headers"]["Authorization"], "Bearer xoxb-123-secret")
        self.assertEqual(call["json"]["channel"], "#ops")
        self.assertEqual(self.one(Channel.SLACK).recipients, ["slack:#ops"])

    @override_settings(SLACK_BOT_TOKEN="xoxb-123-secret", SLACK_CHANNEL="#ops")
    def test_bot_api_errors_are_classified(self, enqueue):
        self.slack.results = [FakeResponse(200, {"ok": False, "error": "ratelimited"})]
        self.notify(key="a")
        self.assertEqual(services.send(self.one(Channel.SLACK).pk), services.RETRY)

        self.slack.results = [FakeResponse(200, {"ok": False, "error": "channel_not_found"})]
        self.notify(key="b")
        second = Notification.objects.get(channel=Channel.SLACK, dedupe_key="b")
        self.assertEqual(services.send(second.pk), services.FAILED)
        self.assertNotIn("xoxb", Notification.objects.get(pk=second.pk).last_error)

    def test_sent_notification_is_never_sent_again(self, enqueue):
        self.notify()
        notification_id = self.one(Channel.SLACK).pk
        services.send(notification_id)
        self.assertEqual(services.send(notification_id), services.NOT_CLAIMED)
        self.assertEqual(len(self.slack.calls), 1)


@patch("apps.notifications.services.enqueue_send")
class EmailSendingTests(NotificationTestCase):
    def test_goes_to_active_owners_and_admins_of_the_shop_only(self, enqueue):
        self.notify()
        services.send(self.one(Channel.EMAIL).pk)

        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(sorted(message.bcc), ["admin@nordlicht.test", "owner@nordlicht.test"])
        self.assertNotIn("staff@nordlicht.test", message.recipients())
        self.assertNotIn("gone@nordlicht.test", message.recipients())
        self.assertNotIn("admin@other.test", message.recipients())
        self.assertIn("[WARNING]", message.subject)
        self.assertEqual(
            self.one(Channel.EMAIL).recipients, ["admin@nordlicht.test", "owner@nordlicht.test"]
        )

    def test_other_shop_notifies_only_its_own_admins(self, enqueue):
        self.notify(shop=self.other_shop)
        services.send(Notification.objects.get(channel=Channel.EMAIL).pk)
        self.assertEqual(mail.outbox[0].bcc, ["admin@other.test"])

    def test_no_recipients_is_skipped(self, enqueue):
        lonely = Shop.objects.create(name="Lonely", domain="lonely.myshopify.com")
        self.notify(shop=lonely)
        result = services.send(Notification.objects.get(channel=Channel.EMAIL).pk)
        self.assertEqual(result, services.SKIPPED_STATUS)
        self.assertEqual(Notification.objects.get(channel=Channel.EMAIL).status, S.SKIPPED)

    def test_smtp_failure_is_retried(self, enqueue):
        self.notify()
        with patch("django.core.mail.EmailMessage.send",
                   side_effect=smtplib.SMTPServerDisconnected("password=hunter2")):
            result = services.send(self.one(Channel.EMAIL).pk)
        self.assertEqual(result, services.RETRY)
        self.assertNotIn("hunter2", self.one(Channel.EMAIL).last_error)


class ResendTests(NotificationTestCase):
    def test_failed_notification_can_be_resent_and_is_audited(self):
        self.slack.results = [FakeResponse(404), FakeResponse(200)]
        self.notify(severity=Severity.INFO)
        notification = self.one(Channel.SLACK)
        services.send(notification.pk)
        notification.refresh_from_db()
        self.assertEqual(notification.status, S.FAILED)

        with self.captureOnCommitCallbacks(execute=True):
            services.resend(notification)

        notification.refresh_from_db()
        self.assertEqual(notification.status, S.SENT)
        self.assertTrue(AuditLog.objects.filter(action="notification.resent").exists())

    def test_only_failed_or_skipped_can_be_resent(self):
        self.notify(severity=Severity.INFO)
        with self.assertRaises(ValueError):
            services.resend(self.one(Channel.SLACK))


class SweeperTests(NotificationTestCase):
    @patch("apps.notifications.services.enqueue_send")
    def test_requeues_pending_messages_that_lost_theirs(self, enqueue):
        with self.captureOnCommitCallbacks(execute=False):
            self.notify(severity=Severity.INFO)
        Notification.objects.update(created_at=timezone.now() - timedelta(minutes=5))

        result = services.dispatch_due()

        self.assertEqual(result["requeued"], 1)
        enqueue.assert_called_once_with(self.one(Channel.SLACK).pk)

    @patch("apps.notifications.services.enqueue_send")
    def test_fresh_and_not_yet_due_messages_are_left_alone(self, enqueue):
        with self.captureOnCommitCallbacks(execute=False):
            self.notify(severity=Severity.INFO, key="fresh")
            self.notify(severity=Severity.INFO, key="later")
        Notification.objects.filter(dedupe_key="later").update(
            next_attempt_at=timezone.now() + timedelta(minutes=10)
        )
        self.assertEqual(services.dispatch_due()["requeued"], 0)


class StockAlertProducerTests(NotificationTestCase):
    def setUp(self):
        super().setUp()
        product = Product.objects.create(
            shop=self.shop, shopify_product_id="gid://shopify/Product/1", name="Zelt", slug="zelt"
        )
        self.variant = ProductVariant.objects.create(
            shop=self.shop, product=product, shopify_variant_id="gid://shopify/ProductVariant/1",
            title="Default", sku="NL-ZELT", price="10", inventory_quantity=20, minimum_stock=10,
        )

    @patch("apps.notifications.services.enqueue_send")
    def test_alert_is_notified_once(self, enqueue):
        record_stock_change(self.variant, 3, source=InventoryMovement.Source.WEBHOOK)

        self.assertEqual(services.collect_stock_alerts(), 1)
        self.assertEqual(services.collect_stock_alerts(), 0)

        slack = self.one(Channel.SLACK)
        self.assertEqual(slack.event_type, EventType.STOCK_ALERT_OPENED)
        self.assertEqual(slack.severity, Severity.WARNING)
        self.assertIn("NL-ZELT", slack.title)
        self.assertTrue(Notification.objects.filter(channel=Channel.EMAIL).exists())

    @patch("apps.notifications.services.enqueue_send")
    def test_out_of_stock_is_critical_and_resolution_is_info(self, enqueue):
        record_stock_change(self.variant, 0, source=InventoryMovement.Source.WEBHOOK)
        services.collect_stock_alerts()
        opened = Notification.objects.get(channel=Channel.SLACK)
        self.assertEqual(opened.severity, Severity.CRITICAL)

        record_stock_change(self.variant, 50, source=InventoryMovement.Source.WEBHOOK)
        services.collect_stock_alerts()
        resolved = Notification.objects.get(
            channel=Channel.SLACK, event_type=EventType.STOCK_ALERT_RESOLVED
        )
        self.assertEqual(resolved.severity, Severity.INFO)
        # Info: no e-mail by default.
        self.assertFalse(
            Notification.objects.filter(
                channel=Channel.EMAIL, event_type=EventType.STOCK_ALERT_RESOLVED
            ).exists()
        )


@patch("apps.notifications.services.enqueue_send")
class OtherProducerTests(NotificationTestCase):
    def test_reconciliation_attention_is_notified_once(self, enqueue):
        run = ReconciliationRun.objects.create(
            shop=self.shop, trigger="scheduled", status="failed", started_at=timezone.now(),
            attention_reason="Reconciliation failed 3 times in a row.", error="boom",
        )
        ReconciliationRun.objects.create(
            shop=self.shop, trigger="scheduled", status="succeeded", started_at=timezone.now()
        )

        self.assertEqual(services.collect_reconciliation_runs(), 1)
        self.assertEqual(services.collect_reconciliation_runs(), 0)
        run.refresh_from_db()
        self.assertIsNotNone(run.notified_at)
        slack = self.one(Channel.SLACK)
        self.assertEqual(slack.severity, Severity.CRITICAL)
        self.assertIn("3 times", slack.body)

    def _processing_event(self, attempts=1):
        return ShopifyWebhookEvent.objects.create(
            shop=self.shop, webhook_id="wh-1", topic="orders/create",
            shop_domain=self.shop.domain, payload={"id": 1},
            status=WebhookEventStatus.PROCESSING, attempts=attempts,
        )

    def test_dead_webhook_event_is_notified(self, enqueue):
        event = self._processing_event()
        outcome = record_failure(event, ValidationError("bad payload"), started=time.monotonic())
        self.assertEqual(outcome, "dead")
        slack = self.one(Channel.SLACK)
        self.assertEqual(slack.event_type, EventType.WEBHOOK_EVENT_DEAD)
        self.assertEqual(slack.context["webhook_event_id"], event.pk)
        self.assertIn("replay_webhook_events --id", slack.body)

    def test_notification_failure_never_breaks_webhook_processing(self, enqueue):
        event = self._processing_event()
        broken = patch("apps.notifications.services.notify", side_effect=RuntimeError("db down"))
        started = time.monotonic()
        with broken:
            outcome = record_failure(event, ValidationError("bad payload"), started=started)
        self.assertEqual(outcome, "dead")
        event.refresh_from_db()
        self.assertEqual(event.status, WebhookEventStatus.DEAD)

    def test_connection_error_notifies_once_per_day(self, enqueue):
        from apps.shopify.client import ShopifyAPIError

        class BrokenClient:
            def test_connection(self):
                raise ShopifyAPIError("401 from Shopify")

        for _ in range(2):
            with self.assertRaises(ShopifyAPIError):
                check_shop_connection(self.shop, client=BrokenClient())
        self.assertEqual(
            Notification.objects.filter(event_type=EventType.SHOP_CONNECTION_ERROR).count(), 2
        )  # one per channel

    def test_uninstall_is_notified(self, enqueue):
        with transaction.atomic():
            uninstall_shop(self.shop)
        slack = self.one(Channel.SLACK)
        self.assertEqual(slack.event_type, EventType.SHOP_UNINSTALLED)
        self.assertEqual(slack.severity, Severity.CRITICAL)


class RedactionTests(TestCase):
    def test_slack_secrets_are_redacted(self):
        text = redact(f"posting to {WEBHOOK_URL} with xoxb-1234-abcd")
        self.assertNotIn("secretpart", text)
        self.assertNotIn("xoxb-1234", text)


class TaskWiringTests(TestCase):
    def test_tasks_are_routed_to_the_notifications_queue_and_scheduled(self):
        from django.conf import settings

        from config import celery_app

        celery_app.loader.import_default_modules()
        for name in ("notifications.send_notification", "notifications.dispatch_due"):
            with self.subTest(name=name):
                self.assertIn(name, celery_app.tasks)
                route = celery_app.amqp.router.route({}, name)
                self.assertEqual(route["queue"].name, "notifications")
        self.assertEqual(
            settings.CELERY_BEAT_SCHEDULE["notifications-dispatch"]["task"],
            "notifications.dispatch_due",
        )

    def test_longest_retry_stays_below_the_visibility_timeout(self):
        from django.conf import settings

        self.assertLess(
            settings.NOTIFICATION_RETRY_MAX_SECONDS,
            settings.CELERY_BROKER_TRANSPORT_OPTIONS["visibility_timeout"],
        )
