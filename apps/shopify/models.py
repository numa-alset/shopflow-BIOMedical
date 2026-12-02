import uuid

from django.db import models


class WebhookEventStatus(models.TextChoices):
    """Lifecycle of a stored webhook delivery.

    pending → processing → succeeded
                         ↘ retry → processing …
                         ↘ dead  → pending (manual requeue)

    Change it only through ``apps.shopify.services.webhook_events``.
    """

    PENDING = "pending", "Pending"
    PROCESSING = "processing", "Processing"
    RETRY = "retry", "Waiting to retry"
    SUCCEEDED = "succeeded", "Succeeded"
    DEAD = "dead", "Dead"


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

    status = models.CharField(
        max_length=20,
        choices=WebhookEventStatus.choices,
        default=WebhookEventStatus.PENDING,
    )

    # Number of processing attempts started (incremented on → processing).
    attempts = models.PositiveIntegerField(
        default=0,
    )

    # When a `retry` event becomes due again. Empty for every other status.
    next_attempt_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    last_error = models.TextField(
        blank=True,
        default="",
    )

    # Ties together the log lines of one delivery: receiver → worker → Shopify API.
    correlation_id = models.UUIDField(
        default=uuid.uuid4,
        editable=False,
        db_index=True,
    )

    # When Shopify says the event happened (X-Shopify-Triggered-At), if sent.
    triggered_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    received_at = models.DateTimeField(
        auto_now_add=True,
    )

    # Start of the most recent processing attempt.
    started_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    # When processing succeeded.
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
        permissions = [
            ("replay_shopifywebhookevent", "Can replay dead webhook events"),
        ]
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
        indexes = [
            # The worker's "what is due?" query.
            models.Index(fields=["status", "next_attempt_at"], name="webhook_event_due_idx"),
        ]

    def __str__(self):
        return f"{self.topic} - {self.webhook_id} ({self.status})"
