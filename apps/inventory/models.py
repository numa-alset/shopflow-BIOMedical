from django.db import models


class InventoryMovement(models.Model):
    """One stock change of one variant (V2-10). Append-only audit history.

    Written only by ``apps.inventory.services.record_stock_change``, which is
    the single place allowed to change ``ProductVariant.inventory_quantity``.
    """

    class Source(models.TextChoices):
        WEBHOOK = "webhook", "Shopify webhook"
        SYNC = "sync", "Catalog sync"
        RECONCILIATION = "reconciliation", "Reconciliation"
        MANUAL = "manual", "Manual"

    # Nullable like the other shop-scoped models (legacy rows without a shop).
    shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="inventory_movements",
    )
    variant = models.ForeignKey(
        "products.ProductVariant",
        on_delete=models.CASCADE,
        related_name="inventory_movements",
    )
    previous_quantity = models.IntegerField()
    new_quantity = models.IntegerField()
    delta = models.IntegerField()
    source = models.CharField(max_length=20, choices=Source.choices)
    # The delivery that caused the change. SET_NULL so purging old webhook
    # events (V2-31) never deletes stock history.
    webhook_event = models.ForeignKey(
        "shopify.ShopifyWebhookEvent",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inventory_movements",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [
            models.Index(
                fields=["shop", "variant", "created_at"],
                name="inv_move_variant_time_idx",
            ),
        ]

    def __str__(self):
        return (
            f"{self.variant_id}: {self.previous_quantity} → {self.new_quantity} "
            f"({self.delta:+d})"
        )

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Inventory movements are append-only and cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Inventory movements are append-only and cannot be deleted.")
