from rest_framework import serializers

from .models import ShopMembership


class ShopMembershipSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(source="shop_id", read_only=True)
    name = serializers.CharField(source="shop.name", read_only=True)
    domain = serializers.CharField(source="shop.domain", read_only=True)
    connection_status = serializers.CharField(
        source="shop.shopify_connection_status", read_only=True
    )
    last_checked_at = serializers.DateTimeField(
        source="shop.shopify_last_checked_at", read_only=True
    )

    class Meta:
        model = ShopMembership
        fields = [
            "id",
            "name",
            "domain",
            "role",
            "connection_status",
            "last_checked_at",
        ]
