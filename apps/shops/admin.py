from django.contrib import admin

from .models import Shop, ShopMembership
from .services import remove_membership, save_membership


class ShopMembershipInline(admin.TabularInline):
    model = ShopMembership
    extra = 1


@admin.register(Shop)
class ShopAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "domain",
        "is_active",
        "shopify_connection_status",
        "created_at",
    ]
    list_filter = ["is_active"]
    search_fields = ["name", "domain"]
    inlines = [ShopMembershipInline]
    exclude = ["shopify_access_token"]

    def save_formset(self, request, form, formset, change):
        if formset.model is not ShopMembership:
            return super().save_formset(request, form, formset, change)

        # Membership changes go through the service so they are audited (V2-20).
        memberships = formset.save(commit=False)
        for membership in formset.deleted_objects:
            remove_membership(membership, actor=request.user)
        for membership in memberships:
            save_membership(membership, actor=request.user)
        formset.save_m2m()


@admin.register(ShopMembership)
class ShopMembershipAdmin(admin.ModelAdmin):
    list_display = ["user", "shop", "role", "created_at"]
    list_filter = ["role", "shop"]
    search_fields = ["user__username", "shop__name", "shop__domain"]

    # Audited through the service layer (V2-20).
    def save_model(self, request, obj, form, change):
        save_membership(obj, actor=request.user)

    def delete_model(self, request, obj):
        remove_membership(obj, actor=request.user)

    def delete_queryset(self, request, queryset):
        for membership in queryset.select_related("user", "shop"):
            remove_membership(membership, actor=request.user)
