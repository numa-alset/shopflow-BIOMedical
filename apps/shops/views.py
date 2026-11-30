from django.shortcuts import render

# Create your views here.
from rest_framework.generics import ListAPIView
from rest_framework.permissions import IsAuthenticated

from .models import ShopMembership
from .serializers import ShopMembershipSerializer


class ShopListView(ListAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = ShopMembershipSerializer

    def get_queryset(self):
        return (
            ShopMembership.objects
            .filter(user=self.request.user, shop__is_active=True)
            .select_related("shop")
        )
