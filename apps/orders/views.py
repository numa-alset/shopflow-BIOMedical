from rest_framework.generics import ListAPIView

from apps.shops.permissions import ShopMembershipPermission

from .models import Order
from .serializers import OrderSerializer


class OrderListView(ListAPIView):
    """Read-only orders of the active shop, newest first. Shopify is the source."""

    permission_classes = [ShopMembershipPermission]
    serializer_class = OrderSerializer
    search_fields = ["name", "shopify_order_id", "customer_email", "items__sku_snapshot"]
    ordering_fields = ["shopify_created_at", "created_at", "total", "status"]
    ordering = ["-shopify_created_at"]

    def get_queryset(self):
        return (
            Order.objects.alive()
            .filter(shop=self.request.shop)
            .prefetch_related("items__variant__product")
            .distinct()
        )
