from rest_framework.generics import ListAPIView
from rest_framework.permissions import IsAuthenticated

from .models import ShopMembership
from .serializers import ShopMembershipSerializer


class ShopListView(ListAPIView):
    """Shops the current user belongs to (used by the UI shop selector)."""

    permission_classes = [IsAuthenticated]
    serializer_class = ShopMembershipSerializer
    pagination_class = None

    def get_queryset(self):
        return (
            ShopMembership.objects
            .filter(user=self.request.user, shop__is_active=True)
            .select_related("shop")
        )
