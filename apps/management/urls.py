from django.urls import path
from rest_framework.routers import DefaultRouter

from apps.shopify.views import ShopifyConnectionTestView, ShopifyDisconnectView

from . import views

router = DefaultRouter()
router.register("webhook-events", views.WebhookEventViewSet, basename="manage-webhook-event")
router.register("notifications", views.NotificationViewSet, basename="manage-notification")
router.register(
    "notification-routes", views.NotificationRouteViewSet, basename="manage-notification-route"
)
router.register(
    "webhook-subscriptions",
    views.WebhookSubscriptionViewSet,
    basename="manage-webhook-subscription",
)
router.register("alerts", views.AlertViewSet, basename="manage-alert")
router.register(
    "reconciliation-runs", views.ReconciliationRunViewSet, basename="manage-reconciliation-run"
)
router.register("audit-log", views.AuditLogViewSet, basename="manage-audit-log")

urlpatterns = [
    path("shop/", views.ShopStatusView.as_view(), name="manage-shop"),
    path(
        "shop/test-connection/",
        ShopifyConnectionTestView.as_view(),
        name="manage-shop-test-connection",
    ),
    path("shop/disconnect/", ShopifyDisconnectView.as_view(), name="manage-shop-disconnect"),
    path("shop/sync-catalog/", views.CatalogSyncView.as_view(), name="manage-shop-sync-catalog"),
    path("shop/sync-orders/", views.OrderSyncView.as_view(), name="manage-shop-sync-orders"),
    path(
        "variants/<int:variant_id>/minimum-stock/",
        views.VariantMinimumStockView.as_view(),
        name="manage-variant-minimum-stock",
    ),
    *router.urls,
]
