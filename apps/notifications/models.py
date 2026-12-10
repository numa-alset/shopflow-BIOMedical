"""Notification outbox and per-shop routing (V2-18)."""

from django.db import models

from apps.notifications.events import Channel, EventType, Severity


class Notification(models.Model):
    """One message for one channel. The row is the outbox: it is saved first, in the
    same transaction as the change that caused it, and a Celery task sends it later.

    ``dedupe_key`` + ``channel`` is unique, so the same fact is never sent twice to the
    same channel (a replayed webhook, a second collector run, two workers).
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Skipped"  # e.g. no e-mail recipients for the shop

    shop = models.ForeignKey(
        "shops.Shop", on_delete=models.CASCADE, related_name="notifications"
    )
    event_type = models.CharField(max_length=50, choices=EventType.choices)
    severity = models.CharField(max_length=10, choices=Severity.choices)
    channel = models.CharField(max_length=10, choices=Channel.choices)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True
    )
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    dedupe_key = models.CharField(max_length=200)
    # E-mail addresses the message went to (filled when sent), for support questions.
    recipients = models.JSONField(default=list, blank=True)
    # IDs of what caused it, e.g. {"alert_id": 4} or {"webhook_event_id": 9}.
    context = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        permissions = [
            ("resend_notification", "Can resend failed notifications"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["channel", "dedupe_key"], name="unique_notification_per_channel"
            ),
        ]
        indexes = [
            models.Index(fields=["status", "next_attempt_at"], name="notification_due_idx"),
            models.Index(fields=["shop", "created_at"], name="notification_shop_idx"),
        ]

    def __str__(self):
        return f"{self.channel}:{self.event_type} [{self.status}] {self.title}"


class NotificationRoute(models.Model):
    """Per-shop override of where one event type goes. No row = the defaults in
    ``events.DEFAULT_CHANNELS`` and ``NOTIFICATION_EMAIL_MIN_SEVERITY``."""

    shop = models.ForeignKey(
        "shops.Shop", on_delete=models.CASCADE, related_name="notification_routes"
    )
    event_type = models.CharField(max_length=50, choices=EventType.choices)
    slack_enabled = models.BooleanField(default=True)
    email_enabled = models.BooleanField(default=True)
    email_min_severity = models.CharField(
        max_length=10, choices=Severity.choices, default=Severity.WARNING
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["shop", "event_type"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "event_type"], name="unique_notification_route"
            ),
        ]

    def __str__(self):
        return f"{self.shop} {self.event_type}"
