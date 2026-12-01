from django.db import models


class ShopifyWebhookEvent(models.Model):

    webhook_id = models.CharField(
        max_length=255,
    )

    topic = models.CharField(
        max_length=100,
    )

    shop_domain = models.CharField(
        max_length=255,
    )

    payload = models.JSONField()

    processed = models.BooleanField(
        default=False,
    )

    processing_error = models.TextField(
        blank=True,
        default="",
    )

    received_at = models.DateTimeField(
        auto_now_add=True,
    )

    processed_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="webhook_events",
    )

    class Meta:
        ordering = ["-received_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "webhook_id"],
                condition=models.Q(shop__isnull=False),
                name="unique_shop_webhook_external_id",
            ),
            models.UniqueConstraint(
                fields=["webhook_id"],
                condition=models.Q(shop__isnull=True),
                name="unique_legacy_webhook_external_id",
            ),
        ]

    def __str__(self):
        return f"{self.topic} - {self.webhook_id}"
