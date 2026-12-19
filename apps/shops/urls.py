from django.urls import path

from .views import CurrentUserView, ShopListView

urlpatterns = [
    path("", ShopListView.as_view(), name="shop-list"),
    path("me/", CurrentUserView.as_view(), name="current-user"),
]
