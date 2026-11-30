from django.urls import path

from .views import (
    ShopifyConnectionTestView,
    ShopifyDisconnectView,
    shopify_webhook_receiver,
)


urlpatterns = [
    path(
        "test-connection/",
        ShopifyConnectionTestView.as_view(),
        name="shopify-test-connection",
    ),
    path(
        "disconnect/",
        ShopifyDisconnectView.as_view(),
        name="shopify-disconnect",
    ),
    path(
        "webhooks/",
        shopify_webhook_receiver,
        name="shopify-webhook-receiver",
    ),
]
