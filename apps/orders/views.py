from rest_framework.response import Response
from rest_framework.views import APIView

from apps.shops.permissions import ShopMembershipPermission

from .models import Order
from .serializers import OrderSerializer


class OrderListView(APIView):
    permission_classes = [ShopMembershipPermission]

    def get(self, request):
        orders = (
            Order.objects
            .filter(shop=request.shop)
            .prefetch_related("items__variant__product")
        )

        serializer = OrderSerializer(orders, many=True)

        return Response(serializer.data)