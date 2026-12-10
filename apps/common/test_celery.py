"""Celery setup (V2-14): routing, Beat, safety limits. No Redis needed (eager mode)."""

from django.conf import settings
from django.test import SimpleTestCase

from apps.common.tasks import ping
from config import celery_app


def queue_for(task_name):
    return celery_app.amqp.router.route({}, task_name)["queue"].name


class CeleryRoutingTests(SimpleTestCase):
    def test_declares_the_four_queues(self):
        names = {queue.name for queue in celery_app.conf.task_queues}
        self.assertEqual(names, {"webhooks", "sync", "notifications", "default"})

    def test_webhook_processing_goes_to_webhooks(self):
        self.assertEqual(queue_for("shopify.process_webhook_event"), "webhooks")

    def test_reconciliation_and_sync_go_to_sync(self):
        for name in (
            "shopify.reconcile_inventory_all",
            "shopify.reconcile_inventory_shop",
            "shopify.sync_webhook_subscriptions_all",
        ):
            with self.subTest(name=name):
                self.assertEqual(queue_for(name), "sync")

    def test_notifications_go_to_notifications(self):
        self.assertEqual(queue_for("notifications.send_alert"), "notifications")

    def test_unrouted_tasks_go_to_default(self):
        for name in ("common.ping", "shopify.process_webhook_events_x"):
            with self.subTest(name=name):
                self.assertEqual(queue_for(name), "default")


class CeleryTaskTests(SimpleTestCase):
    def test_ping_runs_eagerly_in_tests(self):
        self.assertTrue(celery_app.conf.task_always_eager)
        self.assertEqual(ping.delay().get(), "pong")

    def test_every_beat_entry_points_at_a_registered_task(self):
        celery_app.loader.import_default_modules()
        for label, entry in settings.CELERY_BEAT_SCHEDULE.items():
            with self.subTest(entry=label):
                self.assertIn(entry["task"], celery_app.tasks)

    def test_routed_task_names_exist(self):
        celery_app.loader.import_default_modules()
        for name in (
            "shopify.reconcile_inventory_all",
            "shopify.reconcile_inventory_shop",
            "shopify.sync_webhook_subscriptions_all",
        ):
            with self.subTest(name=name):
                self.assertIn(name, celery_app.tasks)


class SafetyLimitTests(SimpleTestCase):
    """The numbers that keep at-least-once delivery safe must stay consistent."""

    def test_hard_time_limit_is_below_the_processing_lease(self):
        # A killed task's event must stay "processing" until its lease runs out.
        self.assertLess(
            settings.CELERY_TASK_TIME_LIMIT, settings.SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS
        )
        self.assertLess(settings.CELERY_TASK_SOFT_TIME_LIMIT, settings.CELERY_TASK_TIME_LIMIT)

    def test_visibility_timeout_is_above_the_longest_retry_delay(self):
        # Otherwise Redis hands a delayed retry out again and it runs twice.
        self.assertGreater(
            settings.CELERY_BROKER_TRANSPORT_OPTIONS["visibility_timeout"],
            settings.SHOPIFY_WEBHOOK_RETRY_MAX_SECONDS,
        )

    def test_publishing_fails_fast_when_redis_is_down(self):
        # The webhook receiver publishes inside the request (V2-15): no connection retries.
        self.assertEqual(settings.CELERY_BROKER_TRANSPORT_OPTIONS["max_retries"], 0)

    def test_at_least_once_settings(self):
        conf = celery_app.conf
        self.assertTrue(conf.task_acks_late)
        self.assertTrue(conf.task_reject_on_worker_lost)
        self.assertEqual(conf.worker_prefetch_multiplier, 1)
        self.assertEqual(conf.accept_content, ["json"])
