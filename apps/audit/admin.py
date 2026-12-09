from django.contrib import admin

from apps.audit.models import AuditLog


@admin.register(AuditLog)
class AuditLogAdmin(admin.ModelAdmin):
    """Read-only audit trail. Entries are append-only (V2-20)."""

    list_display = (
        "created_at",
        "actor_label",
        "action",
        "entity_type",
        "entity_id",
        "shop",
        "ip",
    )
    list_filter = ("action", "shop", "created_at")
    search_fields = ("actor_label", "action", "entity_type", "entity_id", "request_id")
    date_hierarchy = "created_at"
    list_select_related = ("shop",)
    fields = (
        "created_at",
        "actor",
        "actor_label",
        "shop",
        "action",
        "entity_type",
        "entity_id",
        "before",
        "after",
        "ip",
        "request_id",
    )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
