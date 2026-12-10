from django.contrib import admin, messages

from apps.notifications import services
from apps.notifications.models import Notification, NotificationRoute


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = (
        "created_at", "shop", "event_type", "severity", "channel", "status", "attempts", "title",
    )
    list_filter = ("status", "channel", "event_type", "severity", "shop")
    search_fields = ("title", "dedupe_key")
    actions = ("resend_selected",)
    readonly_fields = [f.name for f in Notification._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_resend_permission(self, request):
        return request.user.has_perm("notifications.resend_notification")

    @admin.action(
        description="Resend selected failed/skipped notifications", permissions=["resend"]
    )
    def resend_selected(self, request, queryset):
        count = 0
        for notification in queryset.filter(status__in=("failed", "skipped")):
            services.resend(notification, actor=request.user)
            count += 1
        self.message_user(request, f"{count} notification(s) queued again.", messages.SUCCESS)


@admin.register(NotificationRoute)
class NotificationRouteAdmin(admin.ModelAdmin):
    list_display = (
        "shop", "event_type", "slack_enabled", "email_enabled", "email_min_severity", "updated_at",
    )
    list_filter = ("shop", "event_type")

    def save_model(self, request, obj, form, change):
        # Through the service, so the change is audited (V2-20).
        route = services.set_route(
            obj.shop,
            obj.event_type,
            slack_enabled=obj.slack_enabled,
            email_enabled=obj.email_enabled,
            email_min_severity=obj.email_min_severity,
            actor=request.user,
        )
        obj.pk = route.pk
