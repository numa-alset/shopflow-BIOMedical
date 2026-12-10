import json
import logging

from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import transaction
from django.http import Http404, JsonResponse
from django.utils.dateparse import parse_datetime
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from opentelemetry import trace
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common import metrics
from apps.shopify.models import ShopifyWebhookEvent
from apps.shopify.services.webhook_dispatch import enqueue_event
from apps.shopify.services.webhook_security import (
    verify_shopify_webhook,
)
from apps.shops.domain import normalize_shop_domain
from apps.shops.models import Shop
from apps.shops.permissions import ShopWritePermission
from apps.shops.services import check_shop_connection, disconnect_shop

from .client import ShopifyAPIError
from .constants import COMPLIANCE_TOPICS

logger = logging.getLogger(__name__)


def _parse_triggered_at(value):
    """Parse X-Shopify-Triggered-At; a missing or malformed value is not fatal."""
    if not value:
        return None
    try:
        return parse_datetime(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


@csrf_exempt
@require_POST
def shopify_webhook_receiver(request):
    """
    Receive and verify Shopify webhook requests.
    """

    # 1. Verify Shopify's HMAC signature.
    try:
        is_valid = verify_shopify_webhook(request)

    except Exception:
        logger.exception("Webhook signature verification failed.")
        return JsonResponse(
            {"error": "Webhook verification unavailable"},
            status=500,
        )

    if not is_valid:
        # Topic header is unverified here: don't let it become a metric label.
        metrics.safe_inc(metrics.WEBHOOKS_RECEIVED, topic="unknown", result="rejected_signature")
        logger.warning("Rejected webhook with invalid HMAC.")
        return JsonResponse(
            {"error": "Invalid webhook signature"},
            status=401,
        )

    # 2. Read Shopify webhook metadata.
    topic = request.headers.get("X-Shopify-Topic")
    shop_domain = request.headers.get("X-Shopify-Shop-Domain")
    webhook_id = request.headers.get("X-Shopify-Webhook-Id")

    # 3. Parse the JSON payload only after verification.
    try:
        payload = json.loads(request.body)

    except (json.JSONDecodeError, UnicodeDecodeError):
        metrics.safe_inc(metrics.WEBHOOKS_RECEIVED, topic=topic or "unknown", result="invalid")
        return JsonResponse(
            {"error": "Invalid JSON payload"},
            status=400,
        )

    # 4. Log the received event.
    logger.info(
        "Shopify webhook received: topic=%s shop=%s webhook_id=%s",
        topic,
        shop_domain,
        webhook_id,
    )

    if not webhook_id or not topic or not shop_domain:
        metrics.safe_inc(metrics.WEBHOOKS_RECEIVED, topic=topic or "unknown", result="invalid")
        return JsonResponse(
            {"error": "Missing Shopify webhook headers"},
            status=400,
        )

    try:
        normalized_domain = normalize_shop_domain(shop_domain)
    except ValidationError:
        metrics.safe_inc(metrics.WEBHOOKS_RECEIVED, topic=topic, result="invalid")
        return JsonResponse({"error": "Invalid shop domain"}, status=400)

    # GDPR compliance topics arrive after uninstall, when the shop is inactive (V2-29).
    shops = Shop.objects.filter(domain=normalized_domain)
    if topic not in COMPLIANCE_TOPICS:
        shops = shops.filter(is_active=True)
    shop = shops.first()
    if shop is None:
        metrics.safe_inc(metrics.WEBHOOKS_RECEIVED, topic=topic, result="rejected_shop")
        raise Http404("No active shop for this domain.")

    event, created = ShopifyWebhookEvent.objects.get_or_create(
        webhook_id=webhook_id,
        shop=shop,
        defaults={
            "topic": topic,
            "shop_domain": normalized_domain,
            "payload": payload,
            "triggered_at": _parse_triggered_at(request.headers.get("X-Shopify-Triggered-At")),
        },
    )

    log_fields = {
        "event_id": event.pk,
        "shop_id": shop.pk,
        "topic": topic,
        "webhook_id": webhook_id,
        "correlation_id": str(event.correlation_id),
    }
    metrics.safe_inc(
        metrics.WEBHOOKS_RECEIVED, topic=topic, result="stored" if created else "duplicate"
    )
    current_span = trace.get_current_span()
    current_span.set_attribute("shopflow.topic", topic)
    current_span.set_attribute("shopflow.event_id", event.pk)
    current_span.set_attribute("shopflow.correlation_id", str(event.correlation_id))
    if created:
        logger.info("Shopify webhook stored", extra=log_fields)
        # After commit, so the worker never looks for a row that isn't saved yet (V2-15).
        # Never fails the request: if Redis is down, the sweeper sends it later.
        event_id = event.pk
        transaction.on_commit(lambda: enqueue_event(event_id))
    else:
        logger.info("Duplicate Shopify webhook ignored", extra=log_fields)

    return JsonResponse(
        {
            "success": True,
            "received": True,
            "duplicate": not created,
        },
        status=200,
    )


class ShopifyConnectionTestView(APIView):
    """Health check: call Shopify and record the shop's connection state."""

    permission_classes = [ShopWritePermission]

    @extend_schema(request=None, responses=OpenApiTypes.OBJECT)
    def post(self, request):
        try:
            shop = check_shop_connection(request.shop, actor=request.user)
        except ImproperlyConfigured:
            return Response(
                {"connected": False, "error": "Shopify integration is not configured."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except ShopifyAPIError:
            return Response(
                {"connected": False, "error": "Shopify request failed."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        return Response({"connected": True, "shop": shop})


class ShopifyDisconnectView(APIView):
    """Forget the shop's stored Shopify access token."""

    permission_classes = [ShopWritePermission]

    @extend_schema(request=None, responses=OpenApiTypes.OBJECT)
    def post(self, request):
        disconnect_shop(request.shop, actor=request.user)
        return Response({"connected": False})
