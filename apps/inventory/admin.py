from django.contrib import admin

from apps.inventory.models import InventoryAlert, InventoryMovement, ReconciliationRun


@admin.register(InventoryMovement)
class InventoryMovementAdmin(admin.ModelAdmin):
    """Read-only stock history. Rows are append-only (V2-10)."""

    list_display = (
        "created_at",
        "variant",
        "previous_quantity",
        "new_quantity",
        "delta",
        "source",
        "shop",
        "webhook_event",
    )
    list_filter = ("source", "shop", "created_at")
    search_fields = ("variant__sku", "variant__shopify_variant_id", "variant__product__name")
    date_hierarchy = "created_at"
    list_select_related = ("variant", "variant__product", "shop", "webhook_event")
    raw_id_fields = ("variant", "webhook_event")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ReconciliationRun)
class ReconciliationRunAdmin(admin.ModelAdmin):
    """Read-only run history (V2-23)."""

    list_display = (
        "started_at",
        "shop",
        "trigger",
        "status",
        "variants_checked",
        "variants_fixed",
        "variants_failed",
        "variants_soft_deleted",
        "duration_ms",
        "attention_reason",
    )
    list_filter = ("status", "trigger", "shop")
    date_hierarchy = "started_at"
    list_select_related = ("shop",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(InventoryAlert)
class InventoryAlertAdmin(admin.ModelAdmin):
    """Read-only. Alerts open and resolve with stock and minimum-stock changes (V2-09)."""

    list_display = (
        "triggered_at",
        "variant",
        "kind",
        "status",
        "threshold",
        "quantity_at_trigger",
        "resolved_at",
        "notified_at",
        "shop",
    )
    list_filter = ("status", "kind", "shop")
    search_fields = ("variant__sku", "variant__product__name", "variant__shopify_variant_id")
    date_hierarchy = "triggered_at"
    list_select_related = ("variant", "variant__product", "shop")
    raw_id_fields = ("variant",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
