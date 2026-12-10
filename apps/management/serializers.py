from rest_framework import serializers

from apps.audit.models import AuditLog
from apps.inventory.models import InventoryAlert, ReconciliationRun
from apps.notifications.events import EventType, Severity
from apps.notifications.models import Notification
from apps.shopify.models import ShopifyWebhookEvent, WebhookSubscription
from apps.shops.models import Shop


class WebhookEventListSerializer(serializers.ModelSerializer):
    class Meta:
        model = ShopifyWebhookEvent
        fields = [
            "id", "webhook_id", "topic", "status", "attempts", "next_attempt_at",
            "last_error", "correlation_id", "triggered_at", "received_at", "started_at",
            "processed_at",
        ]
        read_only_fields = fields


class WebhookEventDetailSerializer(WebhookEventListSerializer):
    """Adds the payload. Order payloads hold customer data: owners and admins only."""

    payload = serializers.SerializerMethodField()

    class Meta(WebhookEventListSerializer.Meta):
        fields = [*WebhookEventListSerializer.Meta.fields, "shop_domain", "payload"]
        read_only_fields = fields

    def get_payload(self, event) -> dict | None:
        return event.payload if self.context.get("can_see_payload") else None


class BulkReplaySerializer(serializers.Serializer):
    ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1), required=False, max_length=500
    )
    all_dead = serializers.BooleanField(required=False, default=False)
    topic = serializers.CharField(required=False, allow_blank=False, max_length=100)

    def validate(self, attrs):
        if bool(attrs.get("ids")) == bool(attrs.get("all_dead")):
            raise serializers.ValidationError("Send either ids or all_dead=true.")
        return attrs


class ReplayResultSerializer(serializers.Serializer):
    replayed = serializers.ListField(child=serializers.IntegerField())
    skipped = serializers.ListField(child=serializers.IntegerField())


class WebhookEventStatsSerializer(serializers.Serializer):
    total = serializers.IntegerField()
    by_status = serializers.DictField(child=serializers.IntegerField())
    failure_rate = serializers.FloatField(allow_null=True)


class NotificationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Notification
        fields = [
            "id", "event_type", "severity", "channel", "title", "body", "status", "attempts",
            "next_attempt_at", "sent_at", "last_error", "recipients", "context", "created_at",
        ]
        read_only_fields = fields


class NotificationRouteSerializer(serializers.Serializer):
    event_type = serializers.ChoiceField(choices=EventType.choices, read_only=True)
    slack_enabled = serializers.BooleanField()
    email_enabled = serializers.BooleanField()
    email_min_severity = serializers.ChoiceField(choices=Severity.choices)
    is_default = serializers.BooleanField(read_only=True)


class WebhookSubscriptionSerializer(serializers.ModelSerializer):
    class Meta:
        model = WebhookSubscription
        fields = [
            "id", "topic", "callback_url", "shopify_subscription_id", "status",
            "last_synced_at", "last_error",
        ]
        read_only_fields = fields


class AlertSerializer(serializers.ModelSerializer):
    variant_sku = serializers.CharField(source="variant.sku", read_only=True)
    product_name = serializers.CharField(source="variant.product.name", read_only=True)
    current_quantity = serializers.IntegerField(
        source="variant.inventory_quantity", read_only=True
    )

    class Meta:
        model = InventoryAlert
        fields = [
            "id", "variant", "variant_sku", "product_name", "kind", "status", "threshold",
            "quantity_at_trigger", "current_quantity", "triggered_at",
            "quantity_at_resolution", "resolved_at", "notified_at", "resolution_notified_at",
        ]
        read_only_fields = fields


class ReconciliationRunSerializer(serializers.ModelSerializer):
    triggered_by = serializers.CharField(source="triggered_by.username", default=None)

    class Meta:
        model = ReconciliationRun
        exclude = ["shop"]
        read_only_fields = [f.name for f in ReconciliationRun._meta.fields]


class ShopStatusSerializer(serializers.ModelSerializer):
    connection_status = serializers.CharField(source="shopify_connection_status")
    last_checked_at = serializers.DateTimeField(source="shopify_last_checked_at")
    last_error = serializers.CharField(source="shopify_last_error")
    has_access_token = serializers.SerializerMethodField()
    subscriptions = serializers.SerializerMethodField()

    class Meta:
        model = Shop
        fields = [
            "id", "name", "domain", "is_active", "connection_status", "last_checked_at",
            "last_error", "has_access_token", "subscriptions",
        ]
        read_only_fields = fields

    def get_has_access_token(self, shop) -> bool:
        return bool(shop.shopify_access_token)

    def get_subscriptions(self, shop) -> dict:
        from apps.management.views import subscription_health

        return subscription_health(shop)


class AuditLogSerializer(serializers.ModelSerializer):
    class Meta:
        model = AuditLog
        fields = [
            "id", "created_at", "actor_label", "action", "entity_type", "entity_id",
            "before", "after", "ip", "request_id",
        ]
        read_only_fields = fields
