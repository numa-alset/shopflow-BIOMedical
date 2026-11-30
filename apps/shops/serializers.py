from rest_framework import serializers

from .models import ShopMembership


class ShopMembershipSerializer(serializers.ModelSerializer):
    id = serializers.IntegerField(source="shop_id", read_only=True)
    name = serializers.CharField(source="shop.name", read_only=True)
    domain = serializers.CharField(source="shop.domain", read_only=True)

    class Meta:
        model = ShopMembership
        fields = ["id", "name", "domain", "role"]
