from django.conf import settings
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


class ReconciliationRun(models.Model):
    """One comparison of local stock with Shopify for one shop (V2-23).

    Written by ``apps.shopify.services.reconciliation.reconcile_inventory``.
    Shopify is the source of truth; differences are fixed through
    ``record_stock_change(source="reconciliation")``.
    """

    class Trigger(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        MANUAL = "manual", "Manual"

    class Status(models.TextChoices):
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"

    shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.CASCADE,
        related_name="reconciliation_runs",
    )
    trigger = models.CharField(max_length=10, choices=Trigger.choices)
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.RUNNING)
    started_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True, blank=True)
    duration_ms = models.PositiveIntegerField(null=True, blank=True)

    # Variants Shopify listed that we have locally.
    variants_checked = models.PositiveIntegerField(default=0)
    # Stock corrected to Shopify's value.
    variants_fixed = models.PositiveIntegerField(default=0)
    # A difference that could not be written (see logs).
    variants_failed = models.PositiveIntegerField(default=0)
    # A difference left alone because the variant changed while the run was reading.
    variants_skipped_recent = models.PositiveIntegerField(default=0)
    # Listed by Shopify but not known locally; the nightly catalog sync (V2-37) brings them in.
    variants_unknown = models.PositiveIntegerField(default=0)
    products_soft_deleted = models.PositiveIntegerField(default=0)
    variants_soft_deleted = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True, default="")

    # Why this run needs a person's attention ("" = it doesn't). V2-18 sends one
    # notification for each run with a reason and sets ``notified_at``.
    attention_reason = models.CharField(max_length=255, blank=True, default="")
    notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-started_at", "-pk"]
        indexes = [
            models.Index(fields=["shop", "started_at"], name="recon_shop_time_idx"),
        ]

    def __str__(self):
        return f"{self.shop} {self.started_at:%Y-%m-%d %H:%M} ({self.status})"


class InventoryAlert(models.Model):
    """A variant whose stock is below its minimum (V2-09).

    Opened and resolved only by ``apps.inventory.alerts.evaluate_stock_alerts``,
    which runs inside every stock change and every minimum-stock change. While
    stock stays low the same alert stays open; it is resolved when stock is
    back at or above the minimum.

    Notifications (V2-18) work like an outbox: an alert with an empty
    ``notified_at`` still needs its "opened" message, a resolved alert with an
    empty ``resolution_notified_at`` its "resolved" message. The alert is
    written in the same transaction as the stock change, so a retried webhook
    can't open a second one.
    """

    class Kind(models.TextChoices):
        LOW_STOCK = "low_stock", "Low stock"
        OUT_OF_STOCK = "out_of_stock", "Out of stock"
        OVERSOLD = "oversold", "Oversold"

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        RESOLVED = "resolved", "Resolved"

    shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="inventory_alerts",
    )
    variant = models.ForeignKey(
        "products.ProductVariant",
        on_delete=models.CASCADE,
        related_name="inventory_alerts",
    )
    kind = models.CharField(max_length=20, choices=Kind.choices)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    # ProductVariant.minimum_stock when the alert opened (0 for an oversold
    # alert on a variant without a minimum).
    threshold = models.PositiveIntegerField()
    quantity_at_trigger = models.IntegerField()
    triggered_at = models.DateTimeField()
    quantity_at_resolution = models.IntegerField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    notified_at = models.DateTimeField(null=True, blank=True)
    resolution_notified_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-triggered_at", "-pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["variant", "kind"],
                condition=models.Q(status="active"),
                name="unique_active_alert_per_variant_kind",
            ),
        ]
        indexes = [
            models.Index(fields=["shop", "status", "triggered_at"], name="alert_shop_status_idx"),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} {self.variant_id} ({self.status})"
