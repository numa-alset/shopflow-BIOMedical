"""Customer data privacy (GDPR) and Shopify compliance webhooks (V2-29)."""

import base64
import hashlib
import hmac
import json
from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.inventory.models import InventoryMovement
from apps.orders.models import Order, OrderItem
from apps.products.models import Product, ProductVariant
from apps.shopify.models import ShopifyPrivacyRequest, ShopifyWebhookEvent, WebhookEventStatus
from apps.shopify.webhooks.handlers import process_webhook_event
from apps.shops.models import Shop

Kind = ShopifyPrivacyRequest.Kind


class PrivacyFixtureMixin:
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="privacy.myshopify.com")
        self.other_shop = Shop.objects.create(name="Other", domain="other.myshopify.com")
        self.order = self.make_order(self.shop, 1001, "jane@example.com")
        self.second_order = self.make_order(self.shop, 1002, "jane@example.com")
        self.unrelated = self.make_order(self.shop, 1003, "max@example.com")
        self.other_shop_order = self.make_order(self.other_shop, 1001, "jane@example.com")
        self._counter = 0

    def make_order(self, shop, number, email):
        order = Order.objects.create(
            shop=shop,
            shopify_order_id=f"gid://shopify/Order/{number}",
            customer_email=email,
            total="20.00",
        )
        OrderItem.objects.create(
            order=order, quantity=2, unit_price="10.00", sku_snapshot="Z-1",
            product_title_snapshot="Zelt",
        )
        return order

    def event(self, topic, payload, shop=None):
        self._counter += 1
        shop = shop or self.shop
        return ShopifyWebhookEvent.objects.create(
            shop=shop, webhook_id=f"priv-{self._counter}", topic=topic,
            shop_domain=shop.domain, payload=payload,
        )


def customer_payload(**extra):
    return {
        "shop_id": 1,
        "shop_domain": "privacy.myshopify.com",
        "customer": {"id": 555, "email": "jane@example.com", "phone": "+49 30 123456"},
        **extra,
    }


class DataRequestTests(PrivacyFixtureMixin, TestCase):
    def test_collects_the_customers_stored_data(self):
        event = self.event(
            "customers/data_request",
            customer_payload(orders_requested=[1001], data_request={"id": 9999}),
        )

        result = process_webhook_event(event)

        request = ShopifyPrivacyRequest.objects.get()
        self.assertEqual(result["action"], "collected")
        self.assertEqual(request.kind, Kind.DATA_REQUEST)
        self.assertEqual(request.status, ShopifyPrivacyRequest.Status.COMPLETED)
        self.assertEqual(request.shopify_request_id, "9999")
        self.assertEqual(request.shopify_customer_id, "555")
        exported = {order["shopify_order_id"] for order in request.export["orders"]}
        # Listed orders and orders with the customer's email, this shop only.
        self.assertEqual(exported, {"gid://shopify/Order/1001", "gid://shopify/Order/1002"})
        self.assertEqual(request.export["orders"][0]["items"][0]["sku"], "Z-1")
        self.assertEqual(request.orders_affected, 2)

    def test_nothing_is_changed(self):
        process_webhook_event(self.event("customers/data_request", customer_payload()))

        self.order.refresh_from_db()
        self.assertEqual(self.order.customer_email, "jane@example.com")


class CustomerRedactTests(PrivacyFixtureMixin, TestCase):
    def test_anonymises_the_customers_orders_in_this_shop_only(self):
        event = self.event("customers/redact", customer_payload(orders_to_redact=[1001]))

        result = process_webhook_event(event)

        self.assertEqual(result["orders_anonymized"], 2)
        for order in (self.order, self.second_order):
            order.refresh_from_db()
            self.assertEqual(order.customer_email, "")
            self.assertIsNotNone(order.customer_anonymized_at)
        for order, email in ((self.unrelated, "max@example.com"),
                             (self.other_shop_order, "jane@example.com")):
            order.refresh_from_db()
            self.assertEqual(order.customer_email, email)
        # Order lines (business records) are kept.
        self.assertEqual(self.order.items.count(), 1)

    def test_stored_webhook_payloads_with_the_customer_are_scrubbed(self):
        by_id = self.event("orders/create", {"id": 1001, "email": "jane@example.com",
                                             "customer": {"first_name": "Jane"}})
        by_email = self.event("orders/create", {"id": 7777, "email": "jane@example.com"})
        unrelated = self.event("orders/create", {"id": 1003, "email": "max@example.com"})
        other_shop = self.event("orders/create", {"id": 1001, "email": "jane@example.com"},
                                shop=self.other_shop)
        redact = self.event("customers/redact", customer_payload(orders_to_redact=[1001]))

        process_webhook_event(redact)

        for event in (by_id, by_email):
            event.refresh_from_db()
            self.assertNotIn("jane", json.dumps(event.payload).lower())
            self.assertTrue(event.payload["redacted"])
        for event in (unrelated, other_shop):
            event.refresh_from_db()
            self.assertIn("@example.com", json.dumps(event.payload))
        redact.refresh_from_db()
        self.assertNotIn("jane@example.com", json.dumps(redact.payload))
        self.assertNotIn("123456", json.dumps(redact.payload))

    def test_request_record_keeps_no_personal_data(self):
        process_webhook_event(self.event("customers/redact", customer_payload()))

        request = ShopifyPrivacyRequest.objects.get(kind=Kind.CUSTOMERS_REDACT)
        self.assertEqual(request.shopify_customer_id, "555")
        self.assertNotIn("jane", json.dumps(request.export).lower())

    def test_payload_without_customer_goes_to_dead(self):
        event = self.event("customers/redact", {"shop_domain": "privacy.myshopify.com"})

        call_command("process_shopify_webhooks", stdout=StringIO())

        event.refresh_from_db()
        self.assertEqual(event.status, WebhookEventStatus.DEAD)


class ShopRedactTests(PrivacyFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        product = Product.objects.create(
            shop=self.shop, shopify_product_id="gid://shopify/Product/1", name="P", slug="p"
        )
        variant = ProductVariant.objects.create(
            shop=self.shop, product=product, shopify_variant_id="v1", title="V", price="1"
        )
        InventoryMovement.objects.create(
            shop=self.shop, variant=variant, previous_quantity=0, new_quantity=1, delta=1,
            source=InventoryMovement.Source.SYNC,
        )
        self.old_event = self.event("orders/create", {"id": 1001, "email": "jane@example.com"})

    def run_redact(self):
        event = self.event("shop/redact", {"shop_id": 1, "shop_domain": self.shop.domain})
        call_command("process_shopify_webhooks", stdout=StringIO())
        event.refresh_from_db()
        return event

    def test_deletes_all_data_of_a_disconnected_shop(self):
        Shop.objects.filter(pk=self.shop.pk).update(is_active=False)

        event = self.run_redact()

        self.assertEqual(event.status, WebhookEventStatus.SUCCEEDED)
        self.assertFalse(Shop.objects.filter(pk=self.shop.pk).exists())
        self.assertFalse(Order.objects.filter(shop_id=self.shop.pk).exists())
        self.assertFalse(Product.objects.filter(shop_id=self.shop.pk).exists())
        self.assertFalse(InventoryMovement.objects.filter(shop_id=self.shop.pk).exists())
        self.assertFalse(ShopifyWebhookEvent.objects.filter(pk=self.old_event.pk).exists())
        # Other shops are untouched.
        self.assertTrue(Order.objects.filter(pk=self.other_shop_order.pk).exists())
        # The redact event itself survives, detached and without data, for the record.
        self.assertIsNone(event.shop_id)
        request = ShopifyPrivacyRequest.objects.get(kind=Kind.SHOP_REDACT)
        self.assertEqual(request.status, ShopifyPrivacyRequest.Status.COMPLETED)
        self.assertEqual(request.shop_domain, "privacy.myshopify.com")
        self.assertIsNone(request.shop_id)

    def test_refuses_to_delete_a_shop_that_is_still_connected(self):
        event = self.run_redact()

        self.assertEqual(event.status, WebhookEventStatus.SUCCEEDED)
        self.assertTrue(Shop.objects.filter(pk=self.shop.pk).exists())
        self.assertEqual(Order.objects.filter(shop=self.shop).count(), 3)
        request = ShopifyPrivacyRequest.objects.get(kind=Kind.SHOP_REDACT)
        self.assertEqual(request.status, ShopifyPrivacyRequest.Status.REFUSED)


@override_settings(SHOPIFY_CLIENT_SECRET="shopify-test-secret")
class ComplianceReceiverTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(
            name="Gone", domain="gone.myshopify.com", is_active=False
        )

    def post(self, topic):
        body = json.dumps({"shop_domain": self.shop.domain}).encode()
        digest = hmac.new(b"shopify-test-secret", body, hashlib.sha256).digest()
        return self.client.post(
            reverse("shopify-webhook-receiver"),
            body,
            content_type="application/json",
            HTTP_X_SHOPIFY_HMAC_SHA256=base64.b64encode(digest).decode(),
            HTTP_X_SHOPIFY_TOPIC=topic,
            HTTP_X_SHOPIFY_SHOP_DOMAIN=self.shop.domain,
            HTTP_X_SHOPIFY_WEBHOOK_ID=f"wh-{topic}",
        )

    def test_compliance_topics_are_accepted_for_an_inactive_shop(self):
        for topic in ("shop/redact", "customers/redact", "customers/data_request"):
            with self.subTest(topic=topic):
                self.assertEqual(self.post(topic).status_code, 200)

    def test_other_topics_are_still_rejected_for_an_inactive_shop(self):
        self.assertEqual(self.post("orders/create").status_code, 404)


class RetentionCommandTests(PrivacyFixtureMixin, TestCase):
    def setUp(self):
        super().setUp()
        long_ago = timezone.now() - timedelta(days=400)
        Order.objects.filter(pk__in=[self.order.pk, self.unrelated.pk]).update(
            shopify_created_at=long_ago
        )
        self.old_event = self.event("orders/create", {"id": 1001, "email": "jane@example.com"})
        ShopifyWebhookEvent.objects.filter(pk=self.old_event.pk).update(received_at=long_ago)
        self.recent_event = self.event("orders/create", {"id": 1002, "email": "jane@example.com"})

    def retain(self, *args):
        out = StringIO()
        call_command("apply_customer_data_retention", "--days", "365", *args, stdout=out)
        return out.getvalue()

    def test_old_orders_and_payloads_are_anonymised(self):
        output = self.retain()

        self.order.refresh_from_db()
        self.unrelated.refresh_from_db()
        self.second_order.refresh_from_db()
        self.assertEqual((self.order.customer_email, self.unrelated.customer_email), ("", ""))
        self.assertEqual(self.second_order.customer_email, "jane@example.com")  # recent
        self.old_event.refresh_from_db()
        self.recent_event.refresh_from_db()
        self.assertTrue(self.old_event.payload["redacted"])
        self.assertEqual(self.recent_event.payload["email"], "jane@example.com")
        self.assertIn("2 order(s)", output)

    def test_dry_run_changes_nothing(self):
        output = self.retain("--dry-run")

        self.order.refresh_from_db()
        self.assertEqual(self.order.customer_email, "jane@example.com")
        self.assertIn("dry run", output.lower())

    def test_running_twice_is_safe(self):
        self.retain()
        output = self.retain()

        self.assertIn("0 order(s)", output)

    def test_old_data_request_exports_are_cleared(self):
        request = ShopifyPrivacyRequest.objects.create(
            kind=Kind.DATA_REQUEST, shop=self.shop, shop_domain=self.shop.domain,
            export={"orders": [{"customer_email": "jane@example.com"}]},
        )
        ShopifyPrivacyRequest.objects.filter(pk=request.pk).update(
            created_at=timezone.now() - timedelta(days=31)
        )

        self.retain()

        request.refresh_from_db()
        self.assertEqual(request.export, {})
