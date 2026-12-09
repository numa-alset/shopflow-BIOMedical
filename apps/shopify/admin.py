from django.contrib import admin, messages

from apps.shopify.models import (
    ShopifyPrivacyRequest,
    ShopifyWebhookEvent,
    WebhookEventStatus,
    WebhookSubscription,
)
from apps.shopify.services import webhook_events
from apps.shopify.services.webhook_events import StaleEventState


@admin.register(ShopifyWebhookEvent)
class ShopifyWebhookEventAdmin(admin.ModelAdmin):
    """Read-only view of webhook deliveries.

    Status changes go through apps.shopify.services.webhook_events, never by
    editing rows here. Users with the "Can replay dead webhook events"
    permission get a replay action for dead events.
    """

    actions = ["replay_dead_events"]

    list_display = (
        "id",
        "topic",
        "shop",
        "status",
        "attempts",
        "next_attempt_at",
        "received_at",
        "processed_at",
    )
    list_filter = ("status", "topic", "shop")
    search_fields = ("webhook_id", "correlation_id", "shop_domain", "last_error")
    date_hierarchy = "received_at"
    list_select_related = ("shop",)
    ordering = ("-received_at",)

    fieldsets = (
        (None, {"fields": ("shop", "shop_domain", "topic", "webhook_id", "correlation_id")}),
        ("Lifecycle", {"fields": ("status", "attempts", "next_attempt_at", "last_error")}),
        ("Timing", {"fields": ("triggered_at", "received_at", "started_at", "processed_at")}),
        ("Payload", {"fields": ("payload",), "classes": ("collapse",)}),
    )

    # View-only: with change permission off, Django renders every field read-only.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_replay_permission(self, request):
        return request.user.has_perm("shopify.replay_shopifywebhookevent")

    @admin.action(
        description="Replay selected dead events",
        permissions=["replay"],
    )
    def replay_dead_events(self, request, queryset):
        replayed = skipped = 0
        for event in queryset.select_related("shop").order_by("received_at", "pk"):
            if event.status != WebhookEventStatus.DEAD:
                skipped += 1
                continue
            try:
                webhook_events.requeue(event, actor=request.user)
                replayed += 1
            except StaleEventState:
                skipped += 1
        self.message_user(request, f"Replayed {replayed} dead event(s).", messages.SUCCESS)
        if skipped:
            self.message_user(
                request, f"Skipped {skipped} event(s) that were not dead.", messages.WARNING
            )


@admin.register(ShopifyPrivacyRequest)
class ShopifyPrivacyRequestAdmin(admin.ModelAdmin):
    """GDPR requests from Shopify (V2-29). Read-only accountability record.

    For a data request, copy ``export`` to the merchant; it is cleared after
    PRIVACY_EXPORT_RETENTION_DAYS.
    """

    list_display = ("created_at", "kind", "status", "shop_domain", "orders_affected")
    list_filter = ("kind", "status")
    search_fields = ("shop_domain", "shopify_customer_id", "shopify_request_id")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(WebhookSubscription)
class WebhookSubscriptionAdmin(admin.ModelAdmin):
    """Read-only: rows are written by sync_subscriptions (V2-16)."""

    list_display = ("shop", "topic", "status", "last_synced_at", "callback_url")
    list_filter = ("status", "topic", "shop")
    search_fields = ("shop__domain", "topic", "shopify_subscription_id", "last_error")
    list_select_related = ("shop",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
