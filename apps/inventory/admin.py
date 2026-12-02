from django.contrib import admin

from apps.inventory.models import InventoryMovement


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
