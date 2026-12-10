from django.test import SimpleTestCase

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
            "shopify.reconcile_inventory",
            "shopify.reconcile_all_shops",
            "shopify.sync_products",
            "shopify.sync_webhook_subscriptions",
        ):
            with self.subTest(name=name):
                self.assertEqual(queue_for(name), "sync")

    def test_notifications_go_to_notifications(self):
        self.assertEqual(queue_for("notifications.send_alert"), "notifications")

    def test_unrouted_tasks_go_to_default(self):
        for name in ("shopify.apply_customer_data_retention", "shopify.process_webhook_events_x"):
            with self.subTest(name=name):
                self.assertEqual(queue_for(name), "default")
