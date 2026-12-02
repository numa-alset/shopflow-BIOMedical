SHOPIFY_PRODUCT_GID_PREFIX = "gid://shopify/Product/"

PRODUCT_CREATE_TOPIC = "products/create"
PRODUCT_UPDATE_TOPIC = "products/update"
PRODUCT_DELETE_TOPIC = "products/delete"
INVENTORY_LEVELS_UPDATE_TOPIC = "inventory_levels/update"
ORDERS_CREATE_TOPIC = "orders/create"

# GDPR compliance topics (V2-29). Accepted even for inactive shops: shop/redact
# arrives after the app was uninstalled.
CUSTOMERS_DATA_REQUEST_TOPIC = "customers/data_request"
CUSTOMERS_REDACT_TOPIC = "customers/redact"
SHOP_REDACT_TOPIC = "shop/redact"
COMPLIANCE_TOPICS = frozenset(
    {CUSTOMERS_DATA_REQUEST_TOPIC, CUSTOMERS_REDACT_TOPIC, SHOP_REDACT_TOPIC}
)

SHOPIFY_WEBHOOK_REGISTRATION_TOPICS = [
    "PRODUCTS_CREATE",
    "PRODUCTS_UPDATE",
    "PRODUCTS_DELETE",
    "INVENTORY_LEVELS_UPDATE",
    "ORDERS_CREATE",
]
