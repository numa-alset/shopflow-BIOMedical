from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.generics import ListAPIView
from rest_framework.permissions import IsAdminUser, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import ShopMembership
from .serializers import (
    CurrentUserSerializer,
    ShopCreatedSerializer,
    ShopCreateSerializer,
    ShopMembershipSerializer,
)
from .services import ShopAlreadyExistsError, create_shop


class ShopListView(ListAPIView):
    """Shops the current user belongs to (used by the UI shop selector).

    ``POST`` adds a store of our Shopify organization (staff accounts only, V2-37):
    the caller becomes its owner, the connection is tested and the first catalog
    and order sync are queued.
    """

    serializer_class = ShopMembershipSerializer
    pagination_class = None

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAdminUser()]
        return [IsAuthenticated()]

    def get_queryset(self):
        return (
            ShopMembership.objects
            .filter(user=self.request.user, shop__is_active=True)
            .select_related("shop")
        )

    @extend_schema(request=ShopCreateSerializer, responses={201: ShopCreatedSerializer})
    def post(self, request):
        serializer = ShopCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            shop, queued = create_shop(
                name=serializer.validated_data["name"],
                domain=serializer.validated_data["domain"],
                owner=request.user,
                actor=request.user,
            )
        except ShopAlreadyExistsError:
            return Response(
                {"domain": ["This store has already been added."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        membership = ShopMembership.objects.select_related("shop").get(
            shop=shop, user=request.user
        )
        return Response(
            ShopCreatedSerializer(
                {
                    "shop": membership,
                    "connection_error": shop.shopify_last_error,
                    "catalog_sync_queued": queued,
                }
            ).data,
            status=status.HTTP_201_CREATED,
        )


class CurrentUserView(APIView):
    """Who is signed in, and what they may do outside a shop."""

    permission_classes = [IsAuthenticated]

    @extend_schema(responses=CurrentUserSerializer)
    def get(self, request):
        user = request.user
        return Response(
            CurrentUserSerializer(
                {"id": user.pk, "username": user.get_username(), "can_add_shops": user.is_staff}
            ).data
        )
