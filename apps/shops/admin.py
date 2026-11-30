from django.contrib import admin

from .models import Shop, ShopMembership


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


@admin.register(ShopMembership)
class ShopMembershipAdmin(admin.ModelAdmin):
    list_display = ["user", "shop", "role", "created_at"]
    list_filter = ["role", "shop"]
    search_fields = ["user__username", "shop__name", "shop__domain"]
