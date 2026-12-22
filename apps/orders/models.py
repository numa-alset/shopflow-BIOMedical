from django.db import models
from django.utils import timezone

from apps.products.models import ProductVariant, SoftDeleteQuerySet


class Order(models.Model):
    """Mirror of a Shopify order (V2-22). Written only by ``OrderSyncService``."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        CONFIRMED = "confirmed", "Confirmed"
        SHIPPED = "shipped", "Shipped"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    shopify_order_id = models.CharField(
        max_length=100,
    )

    # The number merchants know, e.g. "#1001".
    name = models.CharField(max_length=50, blank=True)

    customer_email = models.EmailField(blank=True)
    # Set when customer data was removed (customers/redact or retention, V2-29).
    customer_anonymized_at = models.DateTimeField(null=True, blank=True)

    currency = models.CharField(
        max_length=3,
        default="EUR",
    )

    # Derived from the three Shopify fields below (see OrderData.status).
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )

    # Shopify's own states in lower case, e.g. "paid", "partially_fulfilled".
    financial_status = models.CharField(max_length=30, blank=True)
    fulfillment_status = models.CharField(max_length=30, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    total = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        default=0,
    )

    # When the customer ordered. created_at below is when our row was written, which
    # for an imported order can be much later.
    shopify_created_at = models.DateTimeField(default=timezone.now, db_index=True)

    # Shopify's updatedAt from the last applied sync. Older data is never applied.
    shopify_updated_at = models.DateTimeField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="orders",
    )

    # Set by orders/delete. The default manager returns every row; read paths use alive().
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    objects = SoftDeleteQuerySet.as_manager()

    class Meta:
        ordering = ["-shopify_created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "shopify_order_id"],
                condition=models.Q(shop__isnull=False),
                name="unique_shop_order_external_id",
            ),
            models.UniqueConstraint(
                fields=["shopify_order_id"],
                condition=models.Q(shop__isnull=True),
                name="unique_legacy_order_external_id",
            ),
        ]

    def __str__(self):
        return f"Shopify Order {self.name or self.shopify_order_id}"


class OrderItem(models.Model):

    order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="items",
    )

    # Empty only on items stored before V2-22; the next sync fills it.
    shopify_line_item_id = models.CharField(max_length=100, blank=True)

    variant = models.ForeignKey(
        ProductVariant,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_items",
    )

    shopify_variant_id = models.CharField(max_length=100, blank=True)

    sku_snapshot = models.CharField(max_length=100, blank=True)

    product_title_snapshot = models.CharField(max_length=255, blank=True)

    quantity = models.PositiveIntegerField()

    unit_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["order", "shopify_line_item_id"],
                condition=~models.Q(shopify_line_item_id=""),
                name="unique_order_line_item_external_id",
            ),
        ]

    def __str__(self):
        sku = self.sku_snapshot or (self.variant.sku if self.variant_id else "")
        title = self.product_title_snapshot or (
            self.variant.product.name if self.variant_id else "Order item"
        )
        return f"{sku or title} x {self.quantity}"

    @property
    def subtotal(self):
        return self.unit_price * self.quantity
