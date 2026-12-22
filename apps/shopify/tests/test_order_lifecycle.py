"""Orders mirror Shopify through their whole life (V2-22): updates, deletes, full sync."""

from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from apps.audit.models import AuditLog
from apps.orders.models import Order, OrderItem
from apps.products.models import Product, ProductVariant
from apps.shopify.client import ShopifyPermanentError, ShopifyRetryableError
from apps.shopify.constants import REQUIRED_WEBHOOK_TOPICS
from apps.shopify.models import ShopifyWebhookEvent
from apps.shopify.services.order_payloads import order_from_graphql, order_from_webhook
from apps.shopify.services.order_sync import (
    OrderSyncService,
    ShopifyOrderService,
    link_order_items,
    run_manual_order_sync,
)
from apps.shopify.tasks import sync_catalog_shop, sync_orders_all, sync_orders_shop
from apps.shopify.webhooks.handlers import process_webhook_event
from apps.shops.models import Shop

CONNECTED = Shop.ShopifyConnectionStatus.CONNECTED


def webhook_order(number=1, *, updated="2026-12-01T10:00:00+01:00", **fields):
    """An orders/* webhook payload (REST style)."""
    return {
        "id": number,
        "admin_graphql_api_id": f"gid://shopify/Order/{number}",
        "name": f"#{1000 + number}",
        "email": "jane@example.com",
        "currency": "EUR",
        "total_price": "25.00",
        "financial_status": "pending",
        "fulfillment_status": None,
        "cancelled_at": None,
        "created_at": "2026-12-01T09:00:00+01:00",
        "updated_at": updated,
        "line_items": [
            {"id": 11, "variant_id": 111, "sku": "ZELT", "title": "Zelt", "quantity": 2,
             "price": "12.50"},
        ],
        **fields,
    }


def money(amount):
    return {"shopMoney": {"amount": amount}}


def graphql_line(number=11, *, variant=111, quantity=2, price="12.50", **fields):
    return {
        "id": f"gid://shopify/LineItem/{number}",
        "title": "Zelt",
        "sku": "ZELT",
        "quantity": quantity,
        "originalUnitPriceSet": money(price),
        "variant": {"id": f"gid://shopify/ProductVariant/{variant}"} if variant else None,
        **fields,
    }


def graphql_order(number=1, *, lines=None, updated="2026-12-01T09:00:00Z", **fields):
    """An order node as the GraphQL Admin API returns it."""
    return {
        "id": f"gid://shopify/Order/{number}",
        "name": f"#{1000 + number}",
        "email": "jane@example.com",
        "createdAt": "2026-12-01T08:00:00Z",
        "updatedAt": updated,
        "cancelledAt": None,
        "currencyCode": "EUR",
        "displayFinancialStatus": "PENDING",
        "displayFulfillmentStatus": "UNFULFILLED",
        "totalPriceSet": money("25.00"),
        "lineItems": page([graphql_line()] if lines is None else lines),
        **fields,
    }


def page(nodes, cursor=None):
    return {"nodes": nodes, "pageInfo": {"hasNextPage": bool(cursor), "endCursor": cursor}}


class FakeClient:
    """Answers graphql() calls from a list; an exception in the list is raised."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def graphql(self, query, variables=None):
        self.calls.append(variables)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


class OrderFixture:
    def setUp(self):
        self.shop = Shop.objects.create(
            name="Shop", domain="orders.myshopify.com", shopify_connection_status=CONNECTED
        )
        self.service = OrderSyncService(shop=self.shop)
        self._events = 0

    def make_variant(self, number=111, shop=None):
        shop = shop or self.shop
        product = Product.objects.create(
            shop=shop, shopify_product_id=f"gid://shopify/Product/{number}",
            name="Zelt", slug=f"zelt-{number}",
        )
        return ProductVariant.objects.create(
            product=product, shopify_variant_id=f"gid://shopify/ProductVariant/{number}",
            title="Default", sku="ZELT", price="12.50",
        )

    def deliver(self, topic, payload):
        self._events += 1
        event = ShopifyWebhookEvent.objects.create(
            shop=self.shop, webhook_id=f"o-{self._events}", topic=topic,
            shop_domain=self.shop.domain, payload=payload,
        )
        return process_webhook_event(event)

    def full_sync(self, *orders):
        client = FakeClient({"orders": page(list(orders))})
        return OrderSyncService(
            shop=self.shop, order_service=ShopifyOrderService(client=client)
        ).sync_orders()


class OrderPayloadTests(TestCase):
    def test_both_shopify_formats_give_the_same_order(self):
        self.assertEqual(
            order_from_webhook(webhook_order(
                financial_status="paid", fulfillment_status="partial",
            )),
            order_from_graphql(graphql_order(
                displayFinancialStatus="PAID", displayFulfillmentStatus="PARTIALLY_FULFILLED",
                lineItems=[graphql_line()],
            )),
        )

    def test_status_follows_shopify(self):
        S = Order.Status
        cases = [
            ("PENDING", "UNFULFILLED", None, S.PENDING),
            ("AUTHORIZED", "UNFULFILLED", None, S.CONFIRMED),
            ("PAID", "UNFULFILLED", None, S.CONFIRMED),
            ("PAID", "ON_HOLD", None, S.CONFIRMED),
            ("PAID", "PARTIALLY_FULFILLED", None, S.CONFIRMED),
            ("PENDING", "FULFILLED", None, S.SHIPPED),
            ("PAID", "FULFILLED", None, S.COMPLETED),
            ("PARTIALLY_REFUNDED", "FULFILLED", None, S.COMPLETED),
            ("PAID", "FULFILLMENT_NOT_REQUIRED", None, S.COMPLETED),
            ("REFUNDED", "UNFULFILLED", None, S.COMPLETED),
            ("REFUNDED", "UNFULFILLED", "2026-12-02T10:00:00Z", S.CANCELLED),
        ]
        for financial, fulfillment, cancelled, expected in cases:
            with self.subTest(financial=financial, fulfillment=fulfillment, cancelled=cancelled):
                data = order_from_graphql(graphql_order(
                    displayFinancialStatus=financial, displayFulfillmentStatus=fulfillment,
                    cancelledAt=cancelled, lineItems=[],
                ))
                self.assertEqual(data.status, expected)

    def test_unusable_orders_are_rejected(self):
        broken = [
            None,
            graphql_order(lineItems=[], id=None),
            graphql_order(lineItems=[], totalPriceSet=None),
            graphql_order(lineItems=[], createdAt="yesterday"),
            graphql_order(lineItems=[graphql_line(quantity=0)]),
            graphql_order(lineItems=None),
        ]
        for node in broken:
            with self.subTest(node=node), self.assertRaises(ValidationError):
                order_from_graphql(node)


class OrderWebhookTests(OrderFixture, TestCase):
    def test_shopify_sends_us_order_changes(self):
        for topic in ("ORDERS_CREATE", "ORDERS_UPDATED", "ORDERS_DELETE"):
            self.assertIn(topic, REQUIRED_WEBHOOK_TOPICS)

    def test_create_stores_shopify_fields(self):
        self.deliver("orders/create", webhook_order())

        order = Order.objects.get()
        self.assertEqual(order.name, "#1001")
        self.assertEqual(order.financial_status, "pending")
        self.assertEqual(order.fulfillment_status, "unfulfilled")
        self.assertEqual(order.status, Order.Status.PENDING)
        self.assertEqual(
            order.shopify_created_at, datetime(2026, 12, 1, 8, tzinfo=dt_timezone.utc)
        )
        self.assertEqual(
            order.shopify_updated_at, datetime(2026, 12, 1, 9, tzinfo=dt_timezone.utc)
        )
        self.assertEqual(order.items.get().shopify_line_item_id, "gid://shopify/LineItem/11")

    def test_update_changes_the_order(self):
        self.deliver("orders/create", webhook_order())

        self.deliver("orders/updated", webhook_order(
            updated="2026-12-01T12:00:00+01:00", financial_status="paid",
            fulfillment_status="fulfilled", total_price="30.00", email="new@example.com",
        ))

        order = Order.objects.get()
        self.assertEqual(order.status, Order.Status.COMPLETED)
        self.assertEqual(order.financial_status, "paid")
        self.assertEqual(order.fulfillment_status, "fulfilled")
        self.assertEqual(order.total, Decimal("30.00"))
        self.assertEqual(order.customer_email, "new@example.com")

    def test_cancelled_in_shopify(self):
        self.deliver("orders/create", webhook_order(financial_status="paid"))
        self.deliver("orders/updated", webhook_order(
            updated="2026-12-02T10:00:00Z", cancelled_at="2026-12-02T10:00:00Z",
            financial_status="refunded",
        ))

        order = Order.objects.get()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.assertIsNotNone(order.cancelled_at)

    def test_update_of_an_unknown_order_creates_it(self):
        self.deliver("orders/updated", webhook_order())
        self.assertEqual(Order.objects.get().items.count(), 1)

    def test_older_update_never_overwrites_newer_data(self):
        self.deliver("orders/updated", webhook_order(
            updated="2026-12-01T12:00:00Z", financial_status="paid"
        ))

        result = self.deliver("orders/create", webhook_order(updated="2026-12-01T09:00:00Z"))

        self.assertEqual(result["action"], "skipped_stale")
        self.assertEqual(Order.objects.get().financial_status, "paid")

    def test_line_items_follow_the_order_and_keep_their_snapshots(self):
        self.deliver("orders/create", webhook_order())
        kept = OrderItem.objects.get()
        line = webhook_order()["line_items"][0]

        self.deliver("orders/updated", webhook_order(
            updated="2026-12-01T12:00:00Z",
            line_items=[
                {**line, "title": "Renamed", "sku": "NEW", "price": "99.00", "quantity": 3},
                {**line, "id": 12, "title": "Lampe"},
            ],
        ))

        kept.refresh_from_db()
        self.assertEqual(kept.quantity, 3)
        self.assertEqual(
            (kept.product_title_snapshot, kept.sku_snapshot, kept.unit_price),
            ("Zelt", "ZELT", Decimal("12.50")),
        )
        self.assertEqual(OrderItem.objects.count(), 2)

        self.deliver("orders/updated", webhook_order(
            updated="2026-12-01T13:00:00Z", line_items=[{**line, "id": 12}],
        ))
        self.assertEqual(
            OrderItem.objects.get().shopify_line_item_id, "gid://shopify/LineItem/12"
        )

    def test_items_stored_before_line_item_ids_existed_are_adopted(self):
        self.deliver("orders/create", webhook_order())
        OrderItem.objects.update(shopify_line_item_id="")
        before = OrderItem.objects.get()

        self.deliver("orders/updated", webhook_order(updated="2026-12-01T12:00:00Z"))

        after = OrderItem.objects.get()
        self.assertEqual(after.pk, before.pk)
        self.assertEqual(after.shopify_line_item_id, "gid://shopify/LineItem/11")

    def test_variant_deleted_in_shopify_keeps_the_item_link(self):
        variant = self.make_variant()
        self.deliver("orders/create", webhook_order())
        line = {**webhook_order()["line_items"][0], "variant_id": None}

        self.deliver("orders/updated", webhook_order(
            updated="2026-12-01T12:00:00Z", line_items=[line]
        ))

        item = OrderItem.objects.get()
        self.assertEqual(item.variant, variant)
        self.assertEqual(item.shopify_variant_id, variant.shopify_variant_id)

    def test_overlong_line_item_text_is_shortened(self):
        line = webhook_order()["line_items"][0]
        self.deliver("orders/create", webhook_order(
            line_items=[{**line, "sku": "S" * 300, "title": "T" * 300}]
        ))
        item = OrderItem.objects.get()
        self.assertEqual((len(item.sku_snapshot), len(item.product_title_snapshot)), (100, 255))

    def test_redacted_customer_data_does_not_come_back(self):
        self.deliver("orders/create", webhook_order())
        Order.objects.update(customer_email="", customer_anonymized_at=timezone.now())

        self.deliver("orders/updated", webhook_order(
            updated="2026-12-01T12:00:00Z", financial_status="paid"
        ))
        self.full_sync(graphql_order(updated="2026-12-01T13:00:00Z"))

        order = Order.objects.get()
        self.assertEqual(order.customer_email, "")
        self.assertIsNotNone(order.customer_anonymized_at)

    def test_delete_hides_the_order_and_keeps_the_row(self):
        self.deliver("orders/create", webhook_order())

        self.assertEqual(self.deliver("orders/delete", {"id": 1})["action"], "deleted")
        self.assertEqual(self.deliver("orders/delete", {"id": 1})["action"], "already_deleted")
        self.assertEqual(self.deliver("orders/delete", {"id": 99})["action"], "not_found")

        order = Order.objects.get()
        self.assertTrue(order.is_deleted)
        self.assertIsNotNone(order.deleted_at)
        self.assertFalse(Order.objects.alive().exists())

    def test_late_update_does_not_bring_a_deleted_order_back(self):
        self.deliver("orders/create", webhook_order())
        self.deliver("orders/delete", {"id": 1})

        result = self.deliver("orders/updated", webhook_order(updated="2026-12-05T10:00:00Z"))

        self.assertEqual(result["action"], "skipped_deleted")
        self.assertTrue(Order.objects.get().is_deleted)

    def test_full_sync_restores_an_order_shopify_still_lists(self):
        self.deliver("orders/create", webhook_order())
        self.deliver("orders/delete", {"id": 1})

        self.full_sync(graphql_order())

        order = Order.objects.get()
        self.assertFalse(order.is_deleted)
        self.assertIsNone(order.deleted_at)

    def test_order_deleted_while_the_full_sync_was_reading_stays_deleted(self):
        self.deliver("orders/create", webhook_order())
        read_at = timezone.now() - timedelta(minutes=1)
        self.deliver("orders/delete", {"id": 1})

        data = order_from_graphql(graphql_order(lineItems=[graphql_line()]))
        self.service.sync_order_data(data, read_at=read_at)

        self.assertTrue(Order.objects.get().is_deleted)


class FetchOrdersTests(TestCase):
    def fetch(self, *answers):
        self.client_ = FakeClient(*answers)
        return [
            order
            for orders in ShopifyOrderService(client=self.client_).iter_order_pages()
            for order in orders
        ]

    def test_reads_every_page_of_orders_and_line_items(self):
        big = graphql_order(1)
        big["lineItems"] = page([graphql_line(1)], cursor="line-2")

        orders = self.fetch(
            {"orders": page([big], cursor="order-2")},
            {"order": {"lineItems": page([graphql_line(2)])}},
            {"orders": page([graphql_order(2)])},
        )

        self.assertEqual([order["name"] for order in orders], ["#1001", "#1002"])
        self.assertEqual(
            [line["id"] for line in orders[0]["lineItems"]],
            ["gid://shopify/LineItem/1", "gid://shopify/LineItem/2"],
        )
        self.assertEqual(self.client_.calls[1]["after"], "line-2")
        self.assertEqual(self.client_.calls[2]["after"], "order-2")

    def test_app_without_email_access_still_reads_orders(self):
        denied = ShopifyPermanentError(
            "Shopify GraphQL errors: This app is not approved to use the email field."
        )
        without_email = graphql_order()
        del without_email["email"]

        with self.assertLogs("apps.shopify.services.order_sync", level="WARNING"):
            orders = self.fetch(denied, {"orders": page([without_email])})

        self.assertEqual(len(orders), 1)
        self.assertEqual([call["withEmail"] for call in self.client_.calls], [True, False])

    def test_other_shopify_errors_are_not_hidden(self):
        with self.assertRaises(ShopifyPermanentError):
            self.fetch(ShopifyPermanentError("Shopify GraphQL errors: Access denied for orders"))


class FullOrderSyncTests(OrderFixture, TestCase):
    def test_initial_sync_imports_existing_orders(self):
        variant = self.make_variant()

        stats = self.full_sync(graphql_order(1), graphql_order(2, displayFinancialStatus="PAID"))

        self.assertEqual((stats["orders_created"], stats["orders_updated"]), (2, 0))
        first, second = Order.objects.order_by("shopify_order_id")
        self.assertEqual(first.shop, self.shop)
        self.assertEqual(first.customer_email, "jane@example.com")
        self.assertEqual(first.total, Decimal("25.00"))
        self.assertEqual(first.items.get().variant, variant)
        self.assertEqual(second.status, Order.Status.CONFIRMED)

    def test_running_again_updates_and_duplicates_nothing(self):
        self.full_sync(graphql_order())

        stats = self.full_sync(
            graphql_order(updated="2026-12-03T10:00:00Z", displayFinancialStatus="PAID")
        )

        self.assertEqual((stats["orders_created"], stats["orders_updated"]), (0, 1))
        self.assertEqual(Order.objects.get().financial_status, "paid")
        self.assertEqual(OrderItem.objects.count(), 1)

    def test_full_sync_does_not_overwrite_a_newer_webhook(self):
        self.deliver("orders/updated", webhook_order(
            updated="2026-12-05T10:00:00Z", financial_status="paid"
        ))

        stats = self.full_sync(graphql_order(updated="2026-12-04T10:00:00Z"))

        self.assertEqual(stats["orders_skipped"], 1)
        self.assertEqual(Order.objects.get().financial_status, "paid")

    def test_one_unusable_order_does_not_stop_the_sync(self):
        with self.assertLogs("apps.shopify.services.order_sync", level="WARNING"):
            stats = self.full_sync(graphql_order(1, totalPriceSet=None), graphql_order(2))

        self.assertEqual((stats["orders_created"], stats["orders_failed"]), (1, 1))
        self.assertEqual(stats["failed_orders"][0]["order"], "gid://shopify/Order/1")

    def test_missing_email_access_keeps_the_stored_email(self):
        self.deliver("orders/create", webhook_order())
        node = graphql_order(updated="2026-12-03T10:00:00Z")
        del node["email"]

        self.full_sync(node)

        self.assertEqual(Order.objects.get().customer_email, "jane@example.com")

    def test_items_are_linked_once_their_product_arrives(self):
        other = Shop.objects.create(name="Other", domain="other.myshopify.com")
        self.make_variant(shop=other)
        self.full_sync(graphql_order())
        self.assertEqual(link_order_items(self.shop), 0)

        variant = self.make_variant()

        self.assertEqual(link_order_items(self.shop), 1)
        self.assertEqual(OrderItem.objects.get().variant, variant)


@override_settings(CELERY_TASK_ALWAYS_EAGER=False)
class OrderSyncTaskTests(OrderFixture, TestCase):
    SYNC = "apps.shopify.services.order_sync.sync_orders"

    @patch("apps.shopify.tasks.sync_orders_shop.delay")
    def test_nightly_job_fans_out_to_connected_active_shops(self, delay):
        Shop.objects.create(name="D", domain="d.myshopify.com")
        Shop.objects.create(name="I", domain="i.myshopify.com", is_active=False,
                            shopify_connection_status=CONNECTED)
        sync_orders_all()
        delay.assert_called_once_with(self.shop.pk)

    def test_nightly_job_runs_between_catalog_sync_and_retention(self):
        from django.conf import settings

        def at(name):
            schedule = settings.CELERY_BEAT_SCHEDULE[name]["schedule"]
            return min(schedule.hour), min(schedule.minute)

        entry = settings.CELERY_BEAT_SCHEDULE["order-sync-nightly"]
        self.assertEqual(entry["task"], "shopify.sync_orders_all")
        self.assertLess(at("catalog-sync-nightly"), at("order-sync-nightly"))
        # Orders past the retention period are anonymised the same night.
        self.assertLess(at("order-sync-nightly"), at("customer-data-retention-daily"))

    @patch(SYNC, return_value={"success": True, "failed_orders": []})
    def test_scheduled_run_is_not_audited_but_a_manual_one_is(self, sync):
        sync_orders_shop(self.shop.pk)
        sync.assert_called_once_with(shop=self.shop)
        self.assertFalse(AuditLog.objects.filter(action="orders.sync").exists())

        user = get_user_model().objects.create(username="admin")
        sync_orders_shop(self.shop.pk, actor_id=user.pk)
        self.assertEqual(AuditLog.objects.get(action="orders.sync").actor_id, user.pk)

    @patch(SYNC)
    def test_inactive_shop_is_skipped(self, sync):
        Shop.objects.filter(pk=self.shop.pk).update(is_active=False)
        self.assertIsNone(sync_orders_shop(self.shop.pk))
        sync.assert_not_called()

    @patch(SYNC, side_effect=ShopifyRetryableError("Shopify is down"))
    def test_failed_manual_sync_is_audited(self, sync):
        with self.assertRaises(ShopifyRetryableError):
            run_manual_order_sync(self.shop)
        entry = AuditLog.objects.get(action="orders.sync")
        self.assertFalse(entry.after["succeeded"])

    @patch("apps.shopify.services.product_sync.sync_products", return_value={"success": True})
    def test_catalog_sync_links_waiting_order_items(self, sync):
        self.full_sync(graphql_order())
        variant = self.make_variant()

        sync_catalog_shop(self.shop.pk)

        self.assertEqual(OrderItem.objects.get().variant, variant)

    @patch("apps.shopify.management.commands.sync_shopify_orders.run_manual_order_sync")
    def test_command(self, run):
        run.return_value = {
            "success": True, "orders_created": 3, "orders_updated": 1,
            "orders_skipped": 0, "orders_failed": 0, "failed_orders": [],
        }
        out = StringIO()
        call_command("sync_shopify_orders", "--shop-id", str(self.shop.pk), stdout=out)
        run.assert_called_once_with(self.shop)
        self.assertIn("Orders created: 3", out.getvalue())
