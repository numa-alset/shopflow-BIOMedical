"""Idempotent, concurrency-safe webhook processing (V2-12)."""

import threading
import unittest
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.db import connection, transaction
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from apps.orders.models import Order, OrderItem
from apps.products.models import Product, ProductVariant
from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shopify.services import webhook_events
from apps.shopify.services.product_sync import ProductSyncService
from apps.shopify.webhooks.handlers import process_webhook_event
from apps.shops.models import Shop

S = WebhookEventStatus
WORKER = "apps.shopify.management.commands.process_shopify_webhooks.process_webhook_event"


class EventFactoryMixin:
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="idem.myshopify.com")
        self._counter = 0

    def make_event(self, status=S.PENDING, topic="orders/create", payload=None, **fields):
        self._counter += 1
        return ShopifyWebhookEvent.objects.create(
            shop=self.shop,
            webhook_id=f"wh-{self._counter}",
            topic=topic,
            shop_domain=self.shop.domain,
            payload=payload if payload is not None else {"id": self._counter},
            status=status,
            **fields,
        )


@override_settings(SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS=600)
class ClaimDueEventsTests(EventFactoryMixin, TestCase):
    def test_claimed_events_are_marked_processing(self):
        first = self.make_event()
        second = self.make_event(status=S.RETRY, next_attempt_at=timezone.now())

        claimed = webhook_events.claim_due_events(limit=10)

        self.assertEqual([e.pk for e in claimed], [first.pk, second.pk])
        for event in claimed:
            event.refresh_from_db()
            self.assertEqual(event.status, S.PROCESSING)
            self.assertEqual(event.attempts, 1)

    def test_events_that_are_not_due_are_not_claimed(self):
        self.make_event(status=S.RETRY, next_attempt_at=timezone.now() + timedelta(minutes=5))
        self.make_event(status=S.SUCCEEDED)
        self.make_event(status=S.DEAD)
        self.make_event(status=S.PROCESSING, started_at=timezone.now())

        self.assertEqual(webhook_events.claim_due_events(limit=10), [])

    def test_a_claimed_event_is_not_claimed_again(self):
        self.make_event()

        self.assertEqual(len(webhook_events.claim_due_events(limit=10)), 1)
        self.assertEqual(webhook_events.claim_due_events(limit=10), [])

    def test_event_stuck_in_processing_is_reclaimed_after_the_lease(self):
        stuck = self.make_event(
            status=S.PROCESSING,
            attempts=1,
            started_at=timezone.now() - timedelta(seconds=601),
        )

        claimed = webhook_events.claim_due_events(limit=10)

        self.assertEqual([e.pk for e in claimed], [stuck.pk])
        stuck.refresh_from_db()
        self.assertEqual(stuck.status, S.PROCESSING)
        self.assertEqual(stuck.attempts, 2)  # the crashed attempt still counts
        self.assertGreater(stuck.started_at, timezone.now() - timedelta(seconds=5))

    def test_limit_is_respected_oldest_first(self):
        events = [self.make_event() for _ in range(3)]

        claimed = webhook_events.claim_due_events(limit=2)

        self.assertEqual([e.pk for e in claimed], [events[0].pk, events[1].pk])


@unittest.skipUnless(connection.vendor == "postgresql", "SKIP LOCKED needs PostgreSQL")
class ConcurrentClaimTests(EventFactoryMixin, TransactionTestCase):
    """Two workers claiming at the same time never get the same event."""

    def test_rows_locked_by_another_worker_are_skipped(self):
        events = [self.make_event() for _ in range(4)]
        locked = threading.Event()
        release = threading.Event()
        other_worker = {}

        def hold_two_rows():
            try:
                with transaction.atomic():
                    rows = list(webhook_events.lockable_due_events(timezone.now())[:2])
                    other_worker["ids"] = [row.pk for row in rows]
                    locked.set()
                    release.wait(timeout=10)
            finally:
                connection.close()

        thread = threading.Thread(target=hold_two_rows)
        thread.start()
        try:
            self.assertTrue(locked.wait(timeout=10))
            claimed = webhook_events.claim_due_events(limit=10)
        finally:
            release.set()
            thread.join()

        self.assertEqual(other_worker["ids"], [events[0].pk, events[1].pk])
        self.assertEqual([e.pk for e in claimed], [events[2].pk, events[3].pk])


class TransactionBoundaryTests(EventFactoryMixin, TestCase):
    def run_worker(self):
        call_command("process_shopify_webhooks", stdout=StringIO())

    def test_partial_writes_are_rolled_back_when_the_handler_fails(self):
        event = self.make_event()

        def create_then_fail(evt):
            Order.objects.create(shop=self.shop, shopify_order_id="gid://shopify/Order/1", total=1)
            raise RuntimeError("failed halfway")

        with patch(WORKER, side_effect=create_then_fail):
            self.run_worker()

        event.refresh_from_db()
        self.assertEqual(event.status, S.RETRY)
        self.assertFalse(Order.objects.exists())

    def test_effects_and_success_are_committed_together(self):
        event = self.make_event()

        def create_order(evt):
            Order.objects.create(shop=self.shop, shopify_order_id="gid://shopify/Order/2", total=1)

        with patch(WORKER, side_effect=create_order):
            self.run_worker()

        event.refresh_from_db()
        self.assertEqual(event.status, S.SUCCEEDED)
        self.assertTrue(Order.objects.filter(shopify_order_id="gid://shopify/Order/2").exists())


ORDER_PAYLOAD = {
    "id": 5551,
    "total_price": "20.00",
    "currency": "EUR",
    "email": "buyer@example.com",
    "line_items": [{"quantity": 2, "price": "10.00", "title": "Tent", "sku": "T-1"}],
}


def shopify_product(updated_at, title="Zelt", quantity=10):
    return {
        "id": "gid://shopify/Product/42",
        "title": title,
        "handle": "zelt",
        "status": "ACTIVE",
        "updatedAt": updated_at,
        "variants": [
            {
                "id": "gid://shopify/ProductVariant/4201",
                "title": "Default",
                "sku": "Z-1",
                "price": "99.00",
                "inventoryQuantity": quantity,
                "inventoryItem": {"id": "gid://shopify/InventoryItem/4201"},
            }
        ],
    }


class ReplayTests(EventFactoryMixin, TestCase):
    """Processing the same delivery again changes nothing."""

    def test_replayed_order_creates_nothing_new(self):
        event = self.make_event(topic="orders/create", payload=ORDER_PAYLOAD)

        process_webhook_event(event)
        process_webhook_event(event)

        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(OrderItem.objects.count(), 1)

    def test_same_order_from_two_deliveries_creates_one_order(self):
        first = self.make_event(topic="orders/create", payload=ORDER_PAYLOAD)
        second = self.make_event(topic="orders/create", payload=ORDER_PAYLOAD)

        process_webhook_event(first)
        process_webhook_event(second)

        self.assertEqual(Order.objects.count(), 1)

    def test_replayed_product_update_leaves_rows_unchanged(self):
        event = self.make_event(topic="products/update", payload={"id": 42})
        remote = shopify_product("2026-12-02T10:00:00Z")

        # Business data only: Django's auto_now `updated_at` changes on every save.
        fields = ("pk", "sku", "title", "price", "inventory_quantity", "minimum_stock", "product")
        with patch("apps.shopify.webhooks.handlers.get_shopify_product", return_value=remote):
            process_webhook_event(event)
            before = list(ProductVariant.objects.values(*fields))
            process_webhook_event(event)

        self.assertEqual(Product.objects.count(), 1)
        self.assertEqual(list(ProductVariant.objects.values(*fields)), before)


class OutOfOrderProductTests(EventFactoryMixin, TestCase):
    """An older copy of a product never overwrites a newer one."""

    def sync(self, payload):
        return ProductSyncService(product_service=object(), shop=self.shop).sync_product(payload)

    def test_older_product_data_is_skipped(self):
        self.sync(shopify_product("2026-12-02T10:05:00Z", title="New title", quantity=3))

        result = self.sync(shopify_product("2026-12-02T10:00:00Z", title="Old title", quantity=9))

        product = Product.objects.get()
        self.assertTrue(result["skipped_stale"])
        self.assertEqual(product.name, "New title")
        self.assertEqual(product.variants.get().inventory_quantity, 3)

    def test_newer_product_data_is_applied(self):
        self.sync(shopify_product("2026-12-02T10:00:00Z", title="Old title"))

        result = self.sync(shopify_product("2026-12-02T10:05:00Z", title="New title"))

        product = Product.objects.get()
        self.assertFalse(result["skipped_stale"])
        self.assertEqual(product.name, "New title")
        self.assertEqual(product.shopify_updated_at.isoformat(), "2026-12-02T10:05:00+00:00")

    def test_same_timestamp_is_applied(self):
        # Inventory changes don't always bump the product's updatedAt.
        self.sync(shopify_product("2026-12-02T10:00:00Z", quantity=10))

        self.sync(shopify_product("2026-12-02T10:00:00Z", quantity=4))

        self.assertEqual(ProductVariant.objects.get().inventory_quantity, 4)

    def test_missing_timestamp_is_applied(self):
        self.sync(shopify_product("2026-12-02T10:00:00Z", title="First"))
        payload = shopify_product(None, title="No timestamp")

        self.sync(payload)

        self.assertEqual(Product.objects.get().name, "No timestamp")
