"""Webhook subscription management and app/uninstalled (V2-16)."""

import itertools
from io import StringIO
from unittest.mock import Mock, patch

from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from apps.audit.models import AuditLog
from apps.audit.services import Action
from apps.shopify.client import ShopifyAPIError, ShopifyPermanentError
from apps.shopify.constants import REQUIRED_WEBHOOK_TOPICS
from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus, WebhookSubscription
from apps.shopify.services.webhook_subscriptions import (
    CREATE_MUTATION,
    DELETE_MUTATION,
    LIST_QUERY,
    UPDATE_MUTATION,
    sync_all_shops,
    sync_subscriptions,
)
from apps.shopify.webhooks.errors import NonRetryableWebhookError
from apps.shopify.webhooks.handlers import process_webhook_event
from apps.shops.models import Shop
from apps.shops.services import check_shop_connection

URL = "https://hooks.example.com/api/shopify/webhooks/"
OLD_URL = "https://old-tunnel.example.com/api/shopify/webhooks/"


class FakeShopify:
    """Just enough of the GraphQL webhook API, kept in memory."""

    def __init__(self, existing=(), *, page_size=100):
        self.subscriptions = [dict(sub) for sub in existing]
        self.page_size = page_size
        self.calls = []
        self.fail = {}  # mutation name or "list" → exception to raise
        self._next_id = 1000

    def graphql(self, query, variables=None):
        variables = variables or {}
        if query == LIST_QUERY:
            return self._list(variables)
        if query == CREATE_MUTATION:
            return self._mutation("create", variables)
        if query == UPDATE_MUTATION:
            return self._mutation("update", variables)
        if query == DELETE_MUTATION:
            return self._mutation("delete", variables)
        raise AssertionError("unexpected query")

    def _list(self, variables):
        self.calls.append(("list", variables.get("after")))
        if "list" in self.fail:
            raise self.fail["list"]
        start = int(variables.get("after") or 0)
        page = self.subscriptions[start:start + self.page_size]
        has_next = start + self.page_size < len(self.subscriptions)
        return {
            "webhookSubscriptions": {
                "nodes": [dict(sub) for sub in page],
                "pageInfo": {
                    "hasNextPage": has_next,
                    "endCursor": str(start + self.page_size) if has_next else None,
                },
            }
        }

    def _mutation(self, name, variables):
        self.calls.append((name, variables))
        error = self.fail.get((name, variables.get("topic") or variables.get("id")))
        if error:
            raise error
        if name == "create":
            self._next_id += 1
            sub = {
                "id": f"gid://shopify/WebhookSubscription/{self._next_id}",
                "topic": variables["topic"],
                "uri": variables["webhookSubscription"]["uri"],
            }
            self.subscriptions.append(sub)
            return {"webhookSubscriptionCreate": {"webhookSubscription": sub, "userErrors": []}}
        if name == "update":
            sub = self._find(variables["id"])
            sub["uri"] = variables["webhookSubscription"]["uri"]
            return {
                "webhookSubscriptionUpdate": {"webhookSubscription": dict(sub), "userErrors": []}
            }
        self.subscriptions.remove(self._find(variables["id"]))
        return {
            "webhookSubscriptionDelete": {
                "deletedWebhookSubscriptionId": variables["id"],
                "userErrors": [],
            }
        }

    def _find(self, subscription_id):
        return next(sub for sub in self.subscriptions if sub["id"] == subscription_id)

    def mutations(self, name):
        return [call for call in self.calls if call[0] == name]


_ids = itertools.count(5000)


def remote(topic, uri=URL, n=None):
    n = n if n is not None else next(_ids)
    return {"id": f"gid://shopify/WebhookSubscription/{n}", "topic": topic, "uri": uri}


def all_present():
    return [remote(topic, n=i) for i, topic in enumerate(REQUIRED_WEBHOOK_TOPICS)]


@override_settings(SHOPIFY_WEBHOOK_BASE_URL="https://hooks.example.com/")
class SyncSubscriptionsTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="subs.myshopify.com")

    def rows(self):
        return {row.topic: row for row in WebhookSubscription.objects.filter(shop=self.shop)}

    def test_all_present_changes_nothing(self):
        shopify = FakeShopify(all_present())

        summary = sync_subscriptions(self.shop, client=shopify)

        self.assertEqual(summary["unchanged"], list(REQUIRED_WEBHOOK_TOPICS))
        self.assertEqual(summary["created"] + summary["updated"] + summary["deleted"], [])
        self.assertEqual(summary["errors"], {})
        self.assertEqual([call[0] for call in shopify.calls], ["list"])
        rows = self.rows()
        self.assertEqual(set(rows), set(REQUIRED_WEBHOOK_TOPICS))
        for row in rows.values():
            self.assertEqual(row.status, WebhookSubscription.Status.ACTIVE)
            self.assertEqual(row.callback_url, URL)
            self.assertTrue(row.shopify_subscription_id)
            self.assertIsNotNone(row.last_synced_at)

    def test_missing_topics_are_created(self):
        shopify = FakeShopify([remote("ORDERS_CREATE")])

        summary = sync_subscriptions(self.shop, client=shopify)

        expected = [topic for topic in REQUIRED_WEBHOOK_TOPICS if topic != "ORDERS_CREATE"]
        self.assertEqual(summary["created"], expected)
        self.assertIn("APP_UNINSTALLED", summary["created"])
        self.assertEqual(len(shopify.subscriptions), len(REQUIRED_WEBHOOK_TOPICS))
        created = shopify.mutations("create")[0][1]
        self.assertEqual(created["webhookSubscription"], {"uri": URL, "format": "JSON"})
        self.assertTrue(
            all(row.status == WebhookSubscription.Status.ACTIVE for row in self.rows().values())
        )

    def test_wrong_url_is_fixed_in_place(self):
        existing = all_present()
        existing[0]["uri"] = OLD_URL
        shopify = FakeShopify(existing)

        summary = sync_subscriptions(self.shop, client=shopify)

        self.assertEqual(summary["updated"], [REQUIRED_WEBHOOK_TOPICS[0]])
        self.assertEqual(shopify.mutations("create"), [])
        self.assertTrue(all(sub["uri"] == URL for sub in shopify.subscriptions))
        self.assertEqual(
            self.rows()[REQUIRED_WEBHOOK_TOPICS[0]].shopify_subscription_id, existing[0]["id"]
        )

    def test_stale_topics_and_duplicates_are_deleted(self):
        shopify = FakeShopify(
            all_present()
            + [remote("CUSTOMERS_CREATE", n=900), remote("ORDERS_CREATE", OLD_URL, n=901)]
        )
        WebhookSubscription.objects.create(
            shop=self.shop, topic="CUSTOMERS_CREATE", callback_url=URL, status="active"
        )

        summary = sync_subscriptions(self.shop, client=shopify)

        self.assertEqual(sorted(summary["deleted"]), ["CUSTOMERS_CREATE", "ORDERS_CREATE"])
        self.assertEqual(
            sorted(sub["topic"] for sub in shopify.subscriptions), sorted(REQUIRED_WEBHOOK_TOPICS)
        )
        # The duplicate pointing at the old URL went, the correct one stayed.
        orders = [sub for sub in shopify.subscriptions if sub["topic"] == "ORDERS_CREATE"]
        self.assertEqual(orders[0]["uri"], URL)
        self.assertNotIn("CUSTOMERS_CREATE", self.rows())

    def test_list_is_paginated(self):
        shopify = FakeShopify(all_present(), page_size=2)

        summary = sync_subscriptions(self.shop, client=shopify)

        self.assertEqual(len(summary["unchanged"]), len(REQUIRED_WEBHOOK_TOPICS))
        self.assertEqual(len(shopify.mutations("list")), len(REQUIRED_WEBHOOK_TOPICS) / 2)

    def test_one_failing_topic_does_not_stop_the_others(self):
        shopify = FakeShopify([])
        shopify.fail[("create", "ORDERS_CREATE")] = ShopifyPermanentError(
            "Shopify create ORDERS_CREATE failed: Address for this topic has already been taken"
        )

        summary = sync_subscriptions(self.shop, client=shopify)

        self.assertIn("ORDERS_CREATE", summary["errors"])
        self.assertEqual(len(summary["created"]), len(REQUIRED_WEBHOOK_TOPICS) - 1)
        row = self.rows()["ORDERS_CREATE"]
        self.assertEqual(row.status, WebhookSubscription.Status.ERROR)
        self.assertIn("already been taken", row.last_error)

    def test_listing_failure_marks_rows_error_and_raises(self):
        sync_subscriptions(self.shop, client=FakeShopify(all_present()))
        shopify = FakeShopify()
        shopify.fail["list"] = ShopifyAPIError("Shopify GraphQL request failed: HTTP 503.")

        with self.assertRaises(ShopifyAPIError):
            sync_subscriptions(self.shop, client=shopify)

        rows = self.rows().values()
        self.assertTrue(all(row.status == WebhookSubscription.Status.ERROR for row in rows))
        self.assertTrue(all("503" in row.last_error for row in rows))
        last = AuditLog.objects.filter(action=Action.SUBSCRIPTIONS_SYNCED).first()
        self.assertIs(last.after["succeeded"], False)

    def test_run_is_audited(self):
        sync_subscriptions(self.shop, client=FakeShopify([]))

        entry = AuditLog.objects.get(action=Action.SUBSCRIPTIONS_SYNCED)
        self.assertEqual(entry.actor_label, "system")
        self.assertEqual(entry.shop, self.shop)
        self.assertEqual(len(entry.after["created"]), len(REQUIRED_WEBHOOK_TOPICS))

    @override_settings(SHOPIFY_WEBHOOK_BASE_URL="http://insecure.example.com")
    def test_needs_a_public_https_url(self):
        shopify = FakeShopify()

        with self.assertRaises(ImproperlyConfigured):
            sync_subscriptions(self.shop, client=shopify)
        self.assertEqual(shopify.calls, [])

    def test_inactive_shop_is_refused(self):
        self.shop.is_active = False
        self.shop.save()

        with self.assertRaises(ImproperlyConfigured):
            sync_subscriptions(self.shop, client=FakeShopify())

    @patch("apps.shopify.services.webhook_subscriptions.ShopifyClient")
    def test_sync_all_shops_continues_after_a_failure(self, client_class):
        other = Shop.objects.create(name="Other", domain="other-subs.myshopify.com")
        broken = FakeShopify()
        broken.fail["list"] = ShopifyAPIError("down")
        client_class.side_effect = lambda shop: broken if shop.pk == self.shop.pk else FakeShopify()

        results = sync_all_shops()

        self.assertIn("error", results[self.shop.pk])
        self.assertEqual(len(results[other.pk]["created"]), len(REQUIRED_WEBHOOK_TOPICS))


@override_settings(SHOPIFY_WEBHOOK_BASE_URL="https://hooks.example.com")
class SyncCommandTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="cmd-subs.myshopify.com")

    @patch("apps.shopify.services.webhook_subscriptions.ShopifyClient")
    def test_command_syncs_one_shop(self, client_class):
        client_class.return_value = FakeShopify()
        out = StringIO()

        call_command("sync_webhook_subscriptions", "--shop-id", str(self.shop.pk), stdout=out)

        self.assertIn("in sync", out.getvalue())
        self.assertEqual(WebhookSubscription.objects.count(), len(REQUIRED_WEBHOOK_TOPICS))

    @patch("apps.shopify.services.webhook_subscriptions.ShopifyClient")
    def test_old_command_is_an_alias(self, client_class):
        client_class.return_value = FakeShopify()

        call_command(
            "register_shopify_webhooks", "--shop-id", str(self.shop.pk),
            stdout=StringIO(), stderr=StringIO(),
        )

        self.assertEqual(WebhookSubscription.objects.count(), len(REQUIRED_WEBHOOK_TOPICS))

    @patch("apps.shopify.services.webhook_subscriptions.ShopifyClient")
    def test_command_fails_on_errors(self, client_class):
        broken = FakeShopify()
        broken.fail["list"] = ShopifyAPIError("down")
        client_class.return_value = broken

        with self.assertRaises(CommandError):
            call_command(
                "sync_webhook_subscriptions", "--all", stdout=StringIO(), stderr=StringIO()
            )

    def test_unknown_shop(self):
        with self.assertRaises(CommandError):
            call_command("sync_webhook_subscriptions", "--shop-id", "999", stdout=StringIO())


@override_settings(SHOPIFY_WEBHOOK_BASE_URL="https://hooks.example.com")
class SyncOnConnectTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(name="Shop", domain="connect-subs.myshopify.com")

    def client_for(self, shopify):
        shopify.test_connection = Mock(return_value={"name": "Shop"})
        return shopify

    def test_first_successful_connection_syncs_subscriptions(self):
        shopify = self.client_for(FakeShopify())

        check_shop_connection(self.shop, client=shopify)

        self.assertEqual(len(shopify.mutations("create")), len(REQUIRED_WEBHOOK_TOPICS))

    def test_already_connected_shop_is_not_resynced(self):
        self.shop.shopify_connection_status = Shop.ShopifyConnectionStatus.CONNECTED
        self.shop.save()
        shopify = self.client_for(FakeShopify())

        check_shop_connection(self.shop, client=shopify)

        self.assertEqual(shopify.calls, [])

    def test_sync_failure_does_not_fail_the_connection_test(self):
        shopify = self.client_for(FakeShopify())
        shopify.fail["list"] = ShopifyAPIError("down")

        result = check_shop_connection(self.shop, client=shopify)

        self.assertEqual(result, {"name": "Shop"})
        self.shop.refresh_from_db()
        self.assertEqual(self.shop.shopify_connection_status, "connected")

    @override_settings(SHOPIFY_WEBHOOK_BASE_URL="")
    def test_missing_public_url_only_skips_the_sync(self):
        shopify = self.client_for(FakeShopify())

        check_shop_connection(self.shop, client=shopify)

        self.assertEqual(shopify.calls, [])


class AppUninstalledTests(TestCase):
    def setUp(self):
        self.shop = Shop.objects.create(
            name="Shop",
            domain="uninstall.myshopify.com",
            shopify_access_token="shpat_old",
            shopify_connection_status=Shop.ShopifyConnectionStatus.CONNECTED,
        )
        WebhookSubscription.objects.create(
            shop=self.shop, topic="ORDERS_CREATE", callback_url=URL,
            shopify_subscription_id="gid://shopify/WebhookSubscription/1", status="active",
        )

    def event(self, topic="app/uninstalled", webhook_id="u-1"):
        return ShopifyWebhookEvent.objects.create(
            shop=self.shop, webhook_id=webhook_id, topic=topic,
            shop_domain=self.shop.domain, payload={"id": 1, "domain": self.shop.domain},
        )

    def test_shop_becomes_inactive_and_disconnected(self):
        result = process_webhook_event(self.event())

        self.assertEqual(result["action"], "uninstalled")
        self.shop.refresh_from_db()
        self.assertFalse(self.shop.is_active)
        self.assertEqual(self.shop.shopify_connection_status, "disconnected")
        self.assertEqual(self.shop.shopify_access_token, "")
        row = WebhookSubscription.objects.get(shop=self.shop)
        self.assertEqual(row.status, WebhookSubscription.Status.MISSING)
        self.assertEqual(row.shopify_subscription_id, "")

    def test_uninstall_is_audited_as_system(self):
        process_webhook_event(self.event())

        entry = AuditLog.objects.get(action=Action.SHOP_UNINSTALLED)
        self.assertEqual(entry.actor_label, "system")
        self.assertIs(entry.before["is_active"], True)
        self.assertIs(entry.after["is_active"], False)

    def test_later_events_of_the_shop_are_not_processed(self):
        queued = self.event(topic="orders/create", webhook_id="o-1")
        process_webhook_event(self.event())

        queued.refresh_from_db()
        with self.assertRaises(NonRetryableWebhookError):
            process_webhook_event(queued)

    def test_full_worker_run_marks_the_event_succeeded(self):
        event = self.event()

        call_command("process_shopify_webhooks", stdout=StringIO())

        event.refresh_from_db()
        self.assertEqual(event.status, WebhookEventStatus.SUCCEEDED)
