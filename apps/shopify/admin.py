from django.contrib import admin

from apps.shopify.models import ShopifyWebhookEvent


@admin.register(ShopifyWebhookEvent)
class ShopifyWebhookEventAdmin(admin.ModelAdmin):
    """Read-only view of webhook deliveries.

    Status changes go through apps.shopify.services.webhook_events, never by
    editing rows here. Replaying dead events arrives with V2-13.
    """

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
