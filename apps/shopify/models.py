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


class ShopifyPrivacyRequest(models.Model):
    """A GDPR request from Shopify's compliance webhooks (V2-29).

    Kept as an accountability record. It holds no personal data, except
    ``export`` for data requests, which is cleared after
    ``PRIVACY_EXPORT_RETENTION_DAYS``.
    """

    class Kind(models.TextChoices):
        DATA_REQUEST = "customers/data_request", "Customer data request"
        CUSTOMERS_REDACT = "customers/redact", "Customer redaction"
        SHOP_REDACT = "shop/redact", "Shop redaction"

    class Status(models.TextChoices):
        COMPLETED = "completed", "Completed"
        REFUSED = "refused", "Refused"

    kind = models.CharField(max_length=40, choices=Kind.choices)
    status = models.CharField(
        max_length=20, choices=Status.choices, default=Status.COMPLETED
    )
    # SET_NULL: the record must outlive a shop/redact.
    shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="privacy_requests",
    )
    shop_domain = models.CharField(max_length=255)
    shopify_customer_id = models.CharField(max_length=50, blank=True)
    shopify_request_id = models.CharField(max_length=50, blank=True)
    orders_affected = models.PositiveIntegerField(default=0)
    # Data request only: what we store about the customer, for the merchant to send.
    export = models.JSONField(default=dict, blank=True)
    note = models.TextField(blank=True)
    webhook_event = models.ForeignKey(
        ShopifyWebhookEvent,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="privacy_requests",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.kind} for {self.shop_domain} ({self.status})"


class WebhookSubscription(models.Model):
    """One Shopify webhook subscription a shop must have (V2-16).

    Written by ``apps.shopify.services.webhook_subscriptions.sync_subscriptions``,
    which compares Shopify with the required topics and repairs the difference.
    """

    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        MISSING = "missing", "Missing"
        ERROR = "error", "Error"

    shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.CASCADE,
        related_name="webhook_subscriptions",
    )
    # Shopify's GraphQL enum value, e.g. PRODUCTS_CREATE.
    topic = models.CharField(max_length=100)
    callback_url = models.URLField(max_length=500)
    shopify_subscription_id = models.CharField(max_length=255, blank=True, default="")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.MISSING)
    last_synced_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["shop", "topic"]
        constraints = [
            models.UniqueConstraint(fields=["shop", "topic"], name="unique_shop_webhook_topic"),
        ]

    def __str__(self):
        return f"{self.shop} {self.topic} ({self.status})"
