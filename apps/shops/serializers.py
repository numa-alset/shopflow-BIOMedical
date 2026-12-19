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


class ShopCreateSerializer(serializers.Serializer):
    """A store of our Shopify organization (V2-37). The app must be installed on it."""

    name = serializers.CharField(max_length=255, allow_blank=True, required=False, default="")
    domain = serializers.CharField(
        max_length=255,
        help_text="Store handle or <store>.myshopify.com domain.",
    )

    def validate_domain(self, value):
        from django.core.exceptions import ValidationError as DjangoValidationError

        from .domain import normalize_shop_domain
        from .models import Shop

        try:
            domain = normalize_shop_domain(value)
        except DjangoValidationError as error:
            raise serializers.ValidationError(error.messages) from error
        if Shop.objects.filter(domain=domain).exists():
            raise serializers.ValidationError("This store has already been added.")
        return domain


class ShopCreatedSerializer(serializers.Serializer):
    shop = ShopMembershipSerializer()
    connection_error = serializers.CharField(allow_blank=True)
    catalog_sync_queued = serializers.BooleanField()


class CurrentUserSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    username = serializers.CharField()
    # Staff accounts can add stores (V2-37).
    can_add_shops = serializers.BooleanField()
