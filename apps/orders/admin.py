from django.contrib import admin

from .models import Order, OrderItem


class ShopifyMirrorAdmin:
    """View only: orders are created, changed and deleted in Shopify (V2-22)."""

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class OrderItemInline(ShopifyMirrorAdmin, admin.TabularInline):
    model = OrderItem
    extra = 0

    fields = (
        "variant",
        "shopify_variant_id",
        "sku_snapshot",
        "product_title_snapshot",
        "quantity",
        "unit_price",
        "subtotal_display",
    )
    readonly_fields = ("subtotal_display",)

    @admin.display(description="Subtotal")
    def subtotal_display(self, obj):
        return obj.subtotal


@admin.register(Order)
class OrderAdmin(ShopifyMirrorAdmin, admin.ModelAdmin):

    list_display = (
        "__str__",
        "shop",
        "customer_email",
        "status",
        "financial_status",
        "fulfillment_status",
        "total",
        "currency",
        "items_count",
        "is_deleted",
        "shopify_created_at",
    )

    # Soft-deleted orders stay visible here (filter "is deleted").
    list_filter = (
        "is_deleted",
        "shop",
        "status",
        "financial_status",
        "fulfillment_status",
        "shopify_created_at",
    )

    search_fields = (
        "name",
        "shopify_order_id",
        "customer_email",
    )

    list_select_related = ("shop",)

    inlines = [
        OrderItemInline,
    ]

    @admin.display(description="Items")
    def items_count(self, obj):
        return obj.items.count()


@admin.register(OrderItem)
class OrderItemAdmin(ShopifyMirrorAdmin, admin.ModelAdmin):

    list_display = (
        "order",
        "variant",
        "shopify_variant_id",
        "sku_snapshot",
        "product_title_snapshot",
        "quantity",
        "unit_price",
        "subtotal_display",
    )

    search_fields = (
        "order__name",
        "order__shopify_order_id",
        "variant__sku",
        "variant__product__name",
    )

    list_select_related = (
        "order",
        "variant",
        "variant__product",
    )

    @admin.display(description="Subtotal")
    def subtotal_display(self, obj):
        return obj.subtotal
