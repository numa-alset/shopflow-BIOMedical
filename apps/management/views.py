"""Management API (V2-19): inspect and operate everything the backend does.

Every endpoint is scoped to ``request.shop`` (``ShopMembershipPermission``, pick a shop
with ``?shop_id=``). Reads are open to every member; write actions need an owner or
admin (``ShopWritePermission``). Lists are paginated (``?page``, ``?page_size`` ≤ 200).
Every write goes through a service that records an audit entry (V2-20).
"""

import logging
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db.models import Count
from django.utils import timezone
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.models import AuditLog
from apps.inventory.models import InventoryAlert, ReconciliationRun
from apps.management import filters
from apps.management.serializers import (
    AlertSerializer,
    AuditLogSerializer,
    BulkReplaySerializer,
    NotificationRouteSerializer,
    NotificationSerializer,
    ReconciliationRunSerializer,
    ReplayResultSerializer,
    ShopStatusSerializer,
    WebhookEventDetailSerializer,
    WebhookEventListSerializer,
    WebhookEventStatsSerializer,
    WebhookSubscriptionSerializer,
)
from apps.notifications import services as notification_services
from apps.notifications.events import Channel, EventType, Severity
from apps.notifications.models import Notification, NotificationRoute
from apps.products.serializers import ProductVariantSerializer, UpdateMinimumStockSerializer
from apps.products.services.product_service import (
    InvalidMinimumStockError,
    ProductVariantNotFoundError,
    update_variant_minimum_stock,
)
from apps.shopify.client import ShopifyAPIError
from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus, WebhookSubscription
from apps.shopify.services import webhook_events
from apps.shops.models import ShopMembership
from apps.shops.permissions import ShopMembershipPermission, ShopWritePermission
from apps.shops.services import queue_catalog_sync, queue_order_sync

logger = logging.getLogger(__name__)

WRITE_ROLES = {ShopMembership.Role.OWNER, ShopMembership.Role.ADMIN}
SHOP_ID_PARAM = OpenApiParameter(
    "shop_id", int, description="Required when you belong to more than one active shop."
)


def is_writer(request):
    membership = getattr(request, "shop_membership", None)
    return membership is not None and membership.role in WRITE_ROLES


class ShopScopedMixin:
    """Members read; owners/admins run the actions listed in ``write_actions``."""

    write_actions = set()

    def shop_objects(self, model):
        """``model`` rows of the request's shop (none while the schema is generated)."""
        if getattr(self, "swagger_fake_view", False):
            return model.objects.none()
        return model.objects.filter(shop=self.request.shop)

    def get_permissions(self):
        if self.action in self.write_actions:
            return [ShopWritePermission()]
        return [ShopMembershipPermission()]


# --------------------------------------------------------------------------- events
@extend_schema(parameters=[SHOP_ID_PARAM])
class WebhookEventViewSet(ShopScopedMixin, viewsets.ReadOnlyModelViewSet):
    """Webhook events. Filters: ``status`` (comma list), ``topic``,
    ``received_after`` / ``received_before`` (ISO date or datetime); search ``webhook_id``."""

    write_actions = {"replay", "bulk_replay"}
    search_fields = ["webhook_id", "topic"]
    ordering_fields = ["received_at", "attempts", "status"]
    ordering = ["-received_at", "-pk"]

    def get_queryset(self):
        params = self.request.query_params
        queryset = self.shop_objects(ShopifyWebhookEvent)
        queryset = filters.filter_choices(queryset, params, "status", WebhookEventStatus.values)
        queryset = filters.filter_exact(queryset, params, "topic")
        return filters.filter_date_range(queryset, params, "received_at", prefix="received")

    def get_serializer_class(self):
        if self.action == "retrieve":
            return WebhookEventDetailSerializer
        return WebhookEventListSerializer

    def get_serializer_context(self):
        context = super().get_serializer_context()
        context["can_see_payload"] = is_writer(self.request)
        return context

    @extend_schema(responses=WebhookEventListSerializer(many=True))
    @action(detail=False, methods=["get"])
    def dead(self, request):
        """Dead-letter view: events that need a person."""
        queryset = self.filter_queryset(self.get_queryset().filter(status=WebhookEventStatus.DEAD))
        page = self.paginate_queryset(queryset)
        return self.get_paginated_response(WebhookEventListSerializer(page, many=True).data)

    @extend_schema(responses=WebhookEventStatsSerializer)
    @action(detail=False, methods=["get"])
    def stats(self, request):
        """Counts per status and failure rate (dead / finished) for the filtered events."""
        rows = self.get_queryset().order_by().values("status").annotate(count=Count("pk"))
        by_status = {value: 0 for value in WebhookEventStatus.values}
        by_status.update({row["status"]: row["count"] for row in rows})
        finished = by_status[WebhookEventStatus.SUCCEEDED] + by_status[WebhookEventStatus.DEAD]
        rate = round(by_status[WebhookEventStatus.DEAD] / finished, 4) if finished else None
        return Response(
            {"total": sum(by_status.values()), "by_status": by_status, "failure_rate": rate}
        )

    @extend_schema(request=None, responses=WebhookEventListSerializer)
    @action(detail=True, methods=["post"])
    def replay(self, request, pk=None):
        """Replay one dead event (audited)."""
        event = self.get_object()
        if event.status != WebhookEventStatus.DEAD:
            return Response(
                {"detail": "Only dead events can be replayed."}, status=status.HTTP_409_CONFLICT
            )
        webhook_events.requeue(event, actor=request.user)
        return Response(WebhookEventListSerializer(event).data)

    @extend_schema(
        request=BulkReplaySerializer,
        responses=ReplayResultSerializer,
        operation_id="manage_webhook_events_bulk_replay",
    )
    @action(detail=False, methods=["post"], url_path="replay")
    def bulk_replay(self, request):
        """Replay many dead events: ``{"ids": [...]}`` or ``{"all_dead": true, "topic": …}``.
        At most 500 per call; events that aren't dead are skipped."""
        serializer = BulkReplaySerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        queryset = ShopifyWebhookEvent.objects.filter(shop=request.shop)
        if data.get("ids"):
            queryset = queryset.filter(pk__in=data["ids"])
        else:
            queryset = queryset.filter(status=WebhookEventStatus.DEAD)
            if data.get("topic"):
                queryset = queryset.filter(topic=data["topic"])
        replayed, skipped = [], []
        for event in queryset.select_related("shop").order_by("received_at", "pk")[:500]:
            try:
                webhook_events.requeue(event, actor=request.user)
            except (webhook_events.InvalidTransition, webhook_events.StaleEventState):
                skipped.append(event.pk)
            else:
                replayed.append(event.pk)
        return Response({"replayed": replayed, "skipped": skipped})


# --------------------------------------------------------------------------- notifications
@extend_schema(parameters=[SHOP_ID_PARAM])
class NotificationViewSet(ShopScopedMixin, viewsets.ReadOnlyModelViewSet):
    """Notifications. Filters: ``status``, ``channel``, ``event_type``, ``severity``
    (comma lists), ``created_after`` / ``created_before``."""

    serializer_class = NotificationSerializer
    write_actions = {"resend"}
    search_fields = ["title"]
    ordering_fields = ["created_at", "status", "severity"]
    ordering = ["-created_at", "-pk"]

    def get_queryset(self):
        params = self.request.query_params
        queryset = self.shop_objects(Notification)
        queryset = filters.filter_choices(queryset, params, "status", Notification.Status.values)
        queryset = filters.filter_choices(queryset, params, "channel", Channel.values)
        queryset = filters.filter_choices(queryset, params, "event_type", EventType.values)
        queryset = filters.filter_choices(queryset, params, "severity", Severity.values)
        return filters.filter_date_range(queryset, params, "created_at", prefix="created")

    @extend_schema(request=None, responses=NotificationSerializer)
    @action(detail=True, methods=["post"])
    def resend(self, request, pk=None):
        """Send a failed or skipped notification again (audited)."""
        notification = self.get_object()
        try:
            notification_services.resend(notification, actor=request.user)
        except ValueError as error:
            return Response({"detail": str(error)}, status=status.HTTP_409_CONFLICT)
        return Response(NotificationSerializer(notification).data)


def _route_payload(shop, event_type):
    route = NotificationRoute.objects.filter(shop=shop, event_type=event_type).first()
    slack, email, email_min = notification_services.route_for(shop, event_type)
    return {
        "event_type": event_type,
        "slack_enabled": slack,
        "email_enabled": email,
        "email_min_severity": email_min,
        "is_default": route is None,
    }


@extend_schema(parameters=[SHOP_ID_PARAM])
class NotificationRouteViewSet(ShopScopedMixin, viewsets.ViewSet):
    """Effective routing per event type (shop override or default). Owners/admins change it."""

    write_actions = {"update"}
    lookup_field = "event_type"
    lookup_value_regex = r"[a-z_.]+"

    @extend_schema(responses=NotificationRouteSerializer(many=True))
    def list(self, request):
        data = [_route_payload(request.shop, event_type) for event_type in EventType.values]
        return Response(data)

    @extend_schema(responses=NotificationRouteSerializer)
    def retrieve(self, request, event_type=None):
        if event_type not in EventType.values:
            return Response({"detail": "Unknown event type."}, status=status.HTTP_404_NOT_FOUND)
        return Response(_route_payload(request.shop, event_type))

    @extend_schema(request=NotificationRouteSerializer, responses=NotificationRouteSerializer)
    def update(self, request, event_type=None):
        if event_type not in EventType.values:
            return Response({"detail": "Unknown event type."}, status=status.HTTP_404_NOT_FOUND)
        serializer = NotificationRouteSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        notification_services.set_route(
            request.shop, event_type, actor=request.user, **serializer.validated_data
        )
        return Response(_route_payload(request.shop, event_type))


# --------------------------------------------------------------------------- subscriptions
def subscription_health(shop):
    counts = {value: 0 for value in ("active", "missing", "error")}
    rows = (
        WebhookSubscription.objects.filter(shop=shop)
        .order_by().values("status").annotate(count=Count("pk"))
    )
    counts.update({row["status"]: row["count"] for row in rows})
    from apps.shopify.constants import REQUIRED_WEBHOOK_TOPICS

    healthy = counts["active"] >= len(REQUIRED_WEBHOOK_TOPICS) and not (
        counts["missing"] or counts["error"]
    )
    return {**counts, "required": len(REQUIRED_WEBHOOK_TOPICS), "healthy": healthy}


@extend_schema(parameters=[SHOP_ID_PARAM])
class WebhookSubscriptionViewSet(ShopScopedMixin, viewsets.ReadOnlyModelViewSet):
    """Shopify webhook subscriptions of the shop (V2-16)."""

    serializer_class = WebhookSubscriptionSerializer
    write_actions = {"sync"}
    ordering = ["topic"]

    def get_queryset(self):
        return self.shop_objects(WebhookSubscription)

    @action(detail=False, methods=["get"])
    def health(self, request):
        """Counts per status and whether every required topic is active."""
        return Response(subscription_health(request.shop))

    @extend_schema(request=None)
    @action(detail=False, methods=["post"])
    def sync(self, request):
        """Sync now: create missing, fix wrong URLs, delete stale (audited)."""
        from apps.shopify.services.webhook_subscriptions import sync_subscriptions

        try:
            summary = sync_subscriptions(request.shop, actor=request.user)
        except ImproperlyConfigured as error:
            return Response({"detail": str(error)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        except ShopifyAPIError:
            return Response(
                {"detail": "Shopify request failed."}, status=status.HTTP_502_BAD_GATEWAY
            )
        return Response({"summary": summary, "health": subscription_health(request.shop)})


# --------------------------------------------------------------------------- alerts
@extend_schema(parameters=[SHOP_ID_PARAM])
class AlertViewSet(ShopScopedMixin, viewsets.ReadOnlyModelViewSet):
    """Low / out-of-stock alerts. Filters: ``status`` (active, resolved), ``kind``,
    ``triggered_after`` / ``triggered_before``. Set a minimum with
    ``PATCH /api/manage/variants/{id}/minimum-stock/``."""

    serializer_class = AlertSerializer
    search_fields = ["variant__sku", "variant__product__name"]
    ordering_fields = ["triggered_at", "resolved_at", "quantity_at_trigger"]
    ordering = ["-triggered_at", "-pk"]

    def get_queryset(self):
        params = self.request.query_params
        queryset = self.shop_objects(InventoryAlert).select_related(
            "variant", "variant__product"
        )
        queryset = filters.filter_choices(queryset, params, "status", InventoryAlert.Status.values)
        queryset = filters.filter_choices(queryset, params, "kind", InventoryAlert.Kind.values)
        return filters.filter_date_range(queryset, params, "triggered_at", prefix="triggered")


# --------------------------------------------------------------------------- reconciliation
@extend_schema(parameters=[SHOP_ID_PARAM])
class ReconciliationRunViewSet(ShopScopedMixin, viewsets.ReadOnlyModelViewSet):
    """Inventory reconciliation history (V2-23). ``POST …/run/`` starts one now."""

    serializer_class = ReconciliationRunSerializer
    write_actions = {"run"}
    ordering_fields = ["started_at", "variants_fixed"]
    ordering = ["-started_at", "-pk"]

    def get_queryset(self):
        params = self.request.query_params
        queryset = self.shop_objects(ReconciliationRun).select_related(
            "triggered_by"
        )
        queryset = filters.filter_choices(
            queryset, params, "status", ReconciliationRun.Status.values
        )
        return filters.filter_date_range(queryset, params, "started_at", prefix="started")

    @extend_schema(request=None)
    @action(detail=False, methods=["post"])
    def run(self, request):
        """Queue a manual run on the ``sync`` queue (202). 409 while one is running."""
        from apps.shopify.tasks import reconcile_inventory_shop

        shop = request.shop
        if shop.shopify_connection_status != shop.ShopifyConnectionStatus.CONNECTED:
            return Response(
                {"detail": "The shop is not connected to Shopify."},
                status=status.HTTP_409_CONFLICT,
            )
        recent = timezone.now() - timedelta(seconds=settings.RECONCILIATION_RUN_LOCK_SECONDS)
        if ReconciliationRun.objects.filter(
            shop=shop, status=ReconciliationRun.Status.RUNNING, started_at__gte=recent
        ).exists():
            return Response(
                {"detail": "A reconciliation is already running for this shop."},
                status=status.HTTP_409_CONFLICT,
            )
        reconcile_inventory_shop.delay(
            shop.pk, trigger=ReconciliationRun.Trigger.MANUAL, actor_id=request.user.pk
        )
        return Response({"queued": True}, status=status.HTTP_202_ACCEPTED)


# --------------------------------------------------------------------------- shop
@extend_schema(parameters=[SHOP_ID_PARAM])
class ShopStatusView(APIView):
    """Connection status of the shop. Test connection and disconnect live next to it:
    ``POST /api/manage/shop/test-connection/`` and ``…/disconnect/``."""

    permission_classes = [ShopMembershipPermission]

    @extend_schema(responses=ShopStatusSerializer)
    def get(self, request):
        return Response(ShopStatusSerializer(request.shop).data)


class QueueSyncView(APIView):
    """Base for "sync now" endpoints: 409 unless the shop is connected, else 202."""

    permission_classes = [ShopWritePermission]

    def queue(self, shop, actor):
        raise NotImplementedError

    @extend_schema(request=None, responses={202: None})
    def post(self, request):
        shop = request.shop
        if shop.shopify_connection_status != shop.ShopifyConnectionStatus.CONNECTED:
            return Response(
                {"detail": "The shop is not connected to Shopify."},
                status=status.HTTP_409_CONFLICT,
            )
        self.queue(shop, request.user)
        return Response({"queued": True}, status=status.HTTP_202_ACCEPTED)


@extend_schema(parameters=[SHOP_ID_PARAM])
class CatalogSyncView(QueueSyncView):
    """``POST``: queue a full catalog sync of the shop now (V2-37, owners/admins, audited).
    It also runs every night at 01:45 UTC."""

    def queue(self, shop, actor):
        queue_catalog_sync(shop, actor=actor)


@extend_schema(parameters=[SHOP_ID_PARAM])
class OrderSyncView(QueueSyncView):
    """``POST``: queue a full order sync of the shop now (V2-22, owners/admins, audited).
    It also runs every night at 02:10 UTC."""

    def queue(self, shop, actor):
        queue_order_sync(shop, actor=actor)


# --------------------------------------------------------------------------- audit
@extend_schema(parameters=[SHOP_ID_PARAM])
class AuditLogViewSet(ShopScopedMixin, viewsets.ReadOnlyModelViewSet):
    """Audit trail of the shop (owners and admins). Filters: ``action``, ``entity_type``,
    ``entity_id``, ``created_after`` / ``created_before``."""

    serializer_class = AuditLogSerializer
    search_fields = ["actor_label", "action"]

    def get_permissions(self):
        return [ShopWritePermission()]
    ordering = ["-created_at", "-pk"]

    def get_queryset(self):
        params = self.request.query_params
        queryset = self.shop_objects(AuditLog)
        queryset = filters.filter_exact(queryset, params, "action")
        queryset = filters.filter_exact(queryset, params, "entity_type")
        queryset = filters.filter_exact(queryset, params, "entity_id")
        return filters.filter_date_range(queryset, params, "created_at", prefix="created")



# --------------------------------------------------------------------------- minimum stock
@extend_schema(parameters=[SHOP_ID_PARAM])
class VariantMinimumStockView(APIView):
    """Set or clear a variant's minimum stock (opens/resolves alerts, audited).
    Same as ``PATCH /api/products/variants/{id}/minimum-stock/``."""

    permission_classes = [ShopWritePermission]

    @extend_schema(request=UpdateMinimumStockSerializer, responses=ProductVariantSerializer)
    def patch(self, request, variant_id):
        serializer = UpdateMinimumStockSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            variant = update_variant_minimum_stock(
                variant_id=variant_id,
                minimum_stock=serializer.validated_data["minimum_stock"],
                shop_id=request.shop.pk,
                actor=request.user,
            )
        except ProductVariantNotFoundError:
            return Response({"detail": "Product variant not found."}, status=404)
        except InvalidMinimumStockError as error:
            return Response({"minimum_stock": str(error)}, status=400)
        return Response(ProductVariantSerializer(variant).data)
