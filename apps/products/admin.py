from django.contrib import admin

from .models import Product, ProductVariant
from .services.product_service import update_variant_minimum_stock


def _save_minimum_stock(request, variant):
    """minimum_stock is the only editable field; save it through the service so
    the change is audited (V2-20). Deleted variants are not part of the catalog."""
    if variant.is_deleted:
        return
    update_variant_minimum_stock(variant.pk, variant.minimum_stock, actor=request.user)


class ProductVariantInline(admin.TabularInline):
    model = ProductVariant
    extra = 0
    fields = (
        "shopify_variant_id",
        "title",
        "sku",
        "price",
        "inventory_quantity",
        "minimum_stock",
        "stock_status_display",
    )
    readonly_fields = (
        "shopify_variant_id",
        "title",
        "sku",
        "price",
        "inventory_quantity",
        "stock_status_display",
    )

    show_change_link = True

    def has_add_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Stock Status")
    def stock_status_display(self, obj):
        if not obj:
            return "-"

        return obj.stock_status


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):

    list_display = (
        "name",
        "shopify_product_id",
        "status",
        "variants_count",
        "is_deleted",
        "created_at",
    )

    # Soft-deleted products stay visible here (filter "is deleted").
    list_filter = (
        "is_deleted",
        "status",
        "created_at",
    )

    search_fields = (
        "name",
        "shopify_product_id",
        "slug",
    )

    readonly_fields = (
        "shopify_product_id",
        "name",
        "slug",
        "description",
        "status",
        "is_deleted",
        "deleted_at",
        "created_at",
        "updated_at",
    )

    inlines = [
        ProductVariantInline,
    ]

    def save_formset(self, request, form, formset, change):
        if formset.model is not ProductVariant:
            return super().save_formset(request, form, formset, change)
        for variant in formset.save(commit=False):
            _save_minimum_stock(request, variant)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Variants")
    def variants_count(self, obj):
        return obj.variants.count()


@admin.register(ProductVariant)
class ProductVariantAdmin(admin.ModelAdmin):

    list_display = (
        "sku",
        "product",
        "title",
        "price",
        "inventory_quantity",
        "minimum_stock",
        "stock_status_display",
    )

    list_editable = ("minimum_stock",)

    list_filter = (
        "is_deleted",
        "product",
        "minimum_stock",
        "inventory_quantity",
    )

    search_fields = (
        "sku",
        "title",
        "product__name",
        "shopify_variant_id",
    )

    readonly_fields = (
        "shopify_variant_id",
        "product",
        "title",
        "sku",
        "price",
        "inventory_quantity",
        "created_at",
        "updated_at",
    )

    list_select_related = (
        "product",
    )

    def save_model(self, request, obj, form, change):
        _save_minimum_stock(request, obj)

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Stock Status")
    def stock_status_display(self, obj):
        return obj.stock_status
