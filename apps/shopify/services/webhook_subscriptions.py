"""Keep each shop's Shopify webhook subscriptions correct (V2-16).

``sync_subscriptions(shop)`` compares what Shopify has with
``REQUIRED_WEBHOOK_TOPICS`` and repairs the difference:

- a required topic with no subscription is created;
- a subscription pointing at the wrong URL is updated in place;
- duplicates of a required topic and any topic we no longer need are deleted;
- the outcome per topic is stored in ``WebhookSubscription``.

It runs when a shop becomes connected, on demand
(``manage.py sync_webhook_subscriptions``, later the API in V2-19), and daily
through ``sync_all_shops`` once Celery Beat exists (V2-14).

Each topic is handled on its own: a failure on one is recorded on that row and
the others are still repaired.
"""

import logging
from collections import defaultdict

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils import timezone

from apps.audit import services as audit
from apps.common.redaction import redact
from apps.shopify.client import ShopifyAPIError, ShopifyClient, raise_for_user_errors
from apps.shopify.constants import REQUIRED_WEBHOOK_TOPICS
from apps.shopify.models import WebhookSubscription
from apps.shops.models import Shop

logger = logging.getLogger(__name__)

WEBHOOK_PATH = "/api/shopify/webhooks/"
_MAX_ERROR_LENGTH = 500

LIST_QUERY = """
query WebhookSubscriptions($after: String) {
    webhookSubscriptions(first: 100, after: $after) {
        nodes {
            id
            topic
            uri
        }
        pageInfo {
            hasNextPage
            endCursor
        }
    }
}
"""

CREATE_MUTATION = """
mutation WebhookSubscriptionCreate(
    $topic: WebhookSubscriptionTopic!,
    $webhookSubscription: WebhookSubscriptionInput!
) {
    webhookSubscriptionCreate(topic: $topic, webhookSubscription: $webhookSubscription) {
        webhookSubscription {
            id
            topic
            uri
        }
        userErrors {
            field
            message
        }
    }
}
"""

UPDATE_MUTATION = """
mutation WebhookSubscriptionUpdate($id: ID!, $webhookSubscription: WebhookSubscriptionInput!) {
    webhookSubscriptionUpdate(id: $id, webhookSubscription: $webhookSubscription) {
        webhookSubscription {
            id
            topic
            uri
        }
        userErrors {
            field
            message
        }
    }
}
"""

DELETE_MUTATION = """
mutation WebhookSubscriptionDelete($id: ID!) {
    webhookSubscriptionDelete(id: $id) {
        deletedWebhookSubscriptionId
        userErrors {
            field
            message
        }
    }
}
"""


def callback_url():
    """The public URL Shopify must deliver to. Needs SHOPIFY_WEBHOOK_BASE_URL (https)."""
    base_url = (getattr(settings, "SHOPIFY_WEBHOOK_BASE_URL", "") or "").strip().rstrip("/")
    if not base_url.startswith("https://"):
        raise ImproperlyConfigured("SHOPIFY_WEBHOOK_BASE_URL must be a public HTTPS URL.")
    return f"{base_url}{WEBHOOK_PATH}"


def _safe_error(error):
    return redact(error)[:_MAX_ERROR_LENGTH]


# --------------------------------------------------
# Shopify calls
# --------------------------------------------------


def fetch_subscriptions(client):
    """Every webhook subscription this app has on the shop."""
    subscriptions, cursor = [], None
    while True:
        data = client.graphql(LIST_QUERY, {"after": cursor})
        connection = data.get("webhookSubscriptions")
        if not isinstance(connection, dict) or not isinstance(connection.get("nodes"), list):
            raise ShopifyAPIError("Shopify returned an invalid webhook subscription list.")
        for node in connection["nodes"]:
            if not isinstance(node, dict) or not node.get("id") or not node.get("topic"):
                raise ShopifyAPIError("Shopify returned an invalid webhook subscription.")
            subscriptions.append(node)
        page_info = connection.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            return subscriptions
        cursor = page_info.get("endCursor")
        if not cursor:
            raise ShopifyAPIError("Webhook subscription pagination returned no cursor.")


def _subscription_from(result, operation):
    raise_for_user_errors(result, operation)
    subscription = (result or {}).get("webhookSubscription")
    if not subscription or not subscription.get("id"):
        raise ShopifyAPIError(f"Shopify did not return a subscription for {operation}.")
    return subscription


def create_subscription(client, topic, url):
    data = client.graphql(
        CREATE_MUTATION,
        {"topic": topic, "webhookSubscription": {"uri": url, "format": "JSON"}},
    )
    return _subscription_from(data.get("webhookSubscriptionCreate"), f"create {topic}")


def update_subscription(client, subscription_id, url):
    data = client.graphql(
        UPDATE_MUTATION, {"id": subscription_id, "webhookSubscription": {"uri": url}}
    )
    return _subscription_from(data.get("webhookSubscriptionUpdate"), "update")


def delete_subscription(client, subscription_id):
    data = client.graphql(DELETE_MUTATION, {"id": subscription_id})
    result = data.get("webhookSubscriptionDelete")
    raise_for_user_errors(result, "delete")
    if not (result or {}).get("deletedWebhookSubscriptionId"):
        raise ShopifyAPIError("Shopify did not confirm the subscription deletion.")


# --------------------------------------------------
# Sync
# --------------------------------------------------


def _empty_summary():
    return {"created": [], "updated": [], "deleted": [], "unchanged": [], "errors": {}}


def _store(shop, topic, url, *, status, subscription_id="", error="", now):
    WebhookSubscription.objects.update_or_create(
        shop=shop,
        topic=topic,
        defaults={
            "callback_url": url,
            "shopify_subscription_id": subscription_id,
            "status": status,
            "last_error": error,
            "last_synced_at": now,
        },
    )


def _sync_required_topic(client, shop, topic, existing, url, summary, now):
    # Prefer one that already points at us; any others are duplicates.
    keep = next((sub for sub in existing if sub.get("uri") == url), None)
    if keep is None and existing:
        keep = existing[0]
    duplicates = [sub for sub in existing if sub is not keep]

    try:
        if keep is None:
            keep = create_subscription(client, topic, url)
            summary["created"].append(topic)
        elif keep.get("uri") != url:
            keep = update_subscription(client, keep["id"], url)
            summary["updated"].append(topic)
        else:
            summary["unchanged"].append(topic)

        for duplicate in duplicates:
            delete_subscription(client, duplicate["id"])
            summary["deleted"].append(topic)
    except ShopifyAPIError as error:
        message = _safe_error(error)
        summary["errors"][topic] = message
        _store(
            shop,
            topic,
            url,
            status=WebhookSubscription.Status.ERROR,
            subscription_id=(keep or {}).get("id", ""),
            error=message,
            now=now,
        )
        logger.warning("Webhook subscription %s failed for shop %s: %s", topic, shop.pk, message)
        return

    _store(
        shop,
        topic,
        url,
        status=WebhookSubscription.Status.ACTIVE,
        subscription_id=keep["id"],
        now=now,
    )


def _delete_stale(client, topic, subscriptions, summary):
    for subscription in subscriptions:
        try:
            delete_subscription(client, subscription["id"])
            summary["deleted"].append(topic)
        except ShopifyAPIError as error:
            summary["errors"][topic] = _safe_error(error)
            logger.warning("Could not delete stale webhook subscription %s: %s", topic, error)


def _audit(shop, actor, summary, *, succeeded):
    audit.record(
        audit.Action.SUBSCRIPTIONS_SYNCED,
        actor=actor,
        shop=shop,
        entity=shop,
        after={"succeeded": succeeded, **summary},
    )


def sync_subscriptions(shop, *, client=None, actor=None):
    """Make Shopify's subscriptions for ``shop`` match ``REQUIRED_WEBHOOK_TOPICS``.

    Returns ``{"created", "updated", "deleted", "unchanged": [topics], "errors": {topic: msg}}``.
    Raises ``ImproperlyConfigured`` (no public URL, inactive shop) before calling
    Shopify, and ``ShopifyAPIError`` if the current list cannot be read; in that
    case every stored row is marked ``error``. The run is audited (V2-20).
    """
    url = callback_url()
    if not shop.is_active:
        raise ImproperlyConfigured(f"Shop {shop.domain} is inactive.")
    client = client or ShopifyClient(shop=shop)
    now = timezone.now()
    summary = _empty_summary()

    try:
        remote = fetch_subscriptions(client)
    except ShopifyAPIError as error:
        message = _safe_error(error)
        WebhookSubscription.objects.filter(shop=shop).update(
            status=WebhookSubscription.Status.ERROR, last_error=message, last_synced_at=now
        )
        summary["errors"]["*"] = message
        _audit(shop, actor, summary, succeeded=False)
        logger.warning("Could not list webhook subscriptions for shop %s: %s", shop.pk, message)
        raise

    by_topic = defaultdict(list)
    for subscription in remote:
        by_topic[subscription["topic"]].append(subscription)

    for topic in REQUIRED_WEBHOOK_TOPICS:
        _sync_required_topic(client, shop, topic, by_topic.pop(topic, []), url, summary, now)

    for topic, subscriptions in sorted(by_topic.items()):
        _delete_stale(client, topic, subscriptions, summary)

    WebhookSubscription.objects.filter(shop=shop).exclude(
        topic__in=REQUIRED_WEBHOOK_TOPICS
    ).delete()

    _audit(shop, actor, summary, succeeded=not summary["errors"])
    logger.info(
        "Webhook subscriptions synced for shop %s: %s",
        shop.pk,
        {key: len(value) for key, value in summary.items()},
    )
    return summary


def sync_all_shops(*, actor=None):
    """Sync every active shop; one shop failing does not stop the others.

    The daily Celery Beat job (V2-14) calls this. Returns ``{shop_id: summary or error}``.
    """
    results = {}
    for shop in Shop.objects.filter(is_active=True).order_by("pk"):
        try:
            results[shop.pk] = sync_subscriptions(shop, actor=actor)
        except (ShopifyAPIError, ImproperlyConfigured) as error:
            results[shop.pk] = {"error": _safe_error(error)}
    return results


@transaction.atomic
def mark_uninstalled(shop):
    """Shopify removes every subscription when the app is uninstalled."""
    WebhookSubscription.objects.filter(shop=shop).update(
        status=WebhookSubscription.Status.MISSING,
        shopify_subscription_id="",
        last_error="App uninstalled",
        last_synced_at=timezone.now(),
    )
