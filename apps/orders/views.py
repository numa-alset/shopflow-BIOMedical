from rest_framework.generics import ListAPIView

from apps.shops.permissions import ShopMembershipPermission

from .models import Order
from .serializers import OrderSerializer


class OrderListView(ListAPIView):
    """Orders received from Shopify for the active shop (paginated)."""

    permission_classes = [ShopMembershipPermission]
    serializer_class = OrderSerializer
    search_fields = ["shopify_order_id", "customer_email", "items__sku_snapshot"]
    ordering_fields = ["created_at", "total", "status"]
    ordering = ["-created_at"]

    def get_queryset(self):
        return (
            Order.objects
            .filter(shop=self.request.shop)
            .prefetch_related("items__variant__product")
            .distinct()
        )
