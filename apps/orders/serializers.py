from rest_framework import serializers

from .models import Order, OrderItem


class OrderItemSerializer(serializers.ModelSerializer):

    product_name = serializers.SerializerMethodField()

    subtotal = serializers.DecimalField(
        max_digits=12,
        decimal_places=2,
        read_only=True,
    )

    class Meta:
        model = OrderItem
        fields = [
            "id",
            "variant",
            "shopify_variant_id",
            "sku_snapshot",
            "product_title_snapshot",
            "product_name",
            "quantity",
            "unit_price",
            "subtotal",
        ]

        read_only_fields = [
            "id",
            "variant",
            "shopify_variant_id",
            "sku_snapshot",
            "product_title_snapshot",
            "unit_price",
            "subtotal",
        ]

    def get_product_name(self, obj) -> str:
        return obj.product_title_snapshot or (
            obj.variant.product.name if obj.variant_id else ""
        )


class OrderSerializer(serializers.ModelSerializer):

    items = OrderItemSerializer(many=True, read_only=True)

    class Meta:
        model = Order
        fields = [
            "id",
            "shopify_order_id",
            "name",
            "customer_email",
            "currency",
            "status",
            "financial_status",
            "fulfillment_status",
            "cancelled_at",
            "total",
            "items",
            "shopify_created_at",
            "shopify_updated_at",
            "created_at",
        ]
        read_only_fields = fields
