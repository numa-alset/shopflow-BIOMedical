SHOPIFY_PRODUCT_GID_PREFIX = "gid://shopify/Product/"

PRODUCT_CREATE_TOPIC = "products/create"
PRODUCT_UPDATE_TOPIC = "products/update"
PRODUCT_DELETE_TOPIC = "products/delete"
INVENTORY_LEVELS_UPDATE_TOPIC = "inventory_levels/update"
ORDERS_CREATE_TOPIC = "orders/create"
# Sent for every later change: payment, fulfillment, cancellation, refund, edit.
ORDERS_UPDATED_TOPIC = "orders/updated"
ORDERS_DELETE_TOPIC = "orders/delete"
APP_UNINSTALLED_TOPIC = "app/uninstalled"

# GDPR compliance topics (V2-29). Accepted even for inactive shops: shop/redact
# arrives after the app was uninstalled.
CUSTOMERS_DATA_REQUEST_TOPIC = "customers/data_request"
CUSTOMERS_REDACT_TOPIC = "customers/redact"
SHOP_REDACT_TOPIC = "shop/redact"
COMPLIANCE_TOPICS = frozenset(
    {CUSTOMERS_DATA_REQUEST_TOPIC, CUSTOMERS_REDACT_TOPIC, SHOP_REDACT_TOPIC}
)

# Every subscription a connected shop must have (V2-16), as Shopify's GraphQL
# WebhookSubscriptionTopic values. sync_subscriptions creates the missing ones
# and deletes any other topic. ADR 0001 (client credentials, own stores) means
# no GDPR compliance topics here: those are configured on the app, not per shop.
REQUIRED_WEBHOOK_TOPICS = (
    "PRODUCTS_CREATE",
    "PRODUCTS_UPDATE",
    "PRODUCTS_DELETE",
    "INVENTORY_LEVELS_UPDATE",
    "ORDERS_CREATE",
    "ORDERS_UPDATED",
    "ORDERS_DELETE",
    "APP_UNINSTALLED",
)
