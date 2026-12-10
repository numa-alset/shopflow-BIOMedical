"""What can be notified, how serious it is, and where it goes by default (V2-18)."""

from django.db import models


class Severity(models.TextChoices):
    INFO = "info", "Info"
    WARNING = "warning", "Warning"
    CRITICAL = "critical", "Critical"


SEVERITY_RANK = {Severity.INFO: 0, Severity.WARNING: 1, Severity.CRITICAL: 2}


def at_least(severity, minimum):
    """True when ``severity`` is ``minimum`` or more serious."""
    return SEVERITY_RANK[Severity(severity)] >= SEVERITY_RANK[Severity(minimum)]


class Channel(models.TextChoices):
    SLACK = "slack", "Slack"
    EMAIL = "email", "E-mail"


class EventType(models.TextChoices):
    STOCK_ALERT_OPENED = "stock_alert.opened", "Low / out of stock (opened)"
    STOCK_ALERT_RESOLVED = "stock_alert.resolved", "Stock back to normal"
    WEBHOOK_EVENT_DEAD = "webhook_event.dead", "Webhook event failed permanently"
    SHOP_CONNECTION_ERROR = "shop.connection_error", "Shopify connection error"
    SHOP_UNINSTALLED = "shop.uninstalled", "App uninstalled"
    RECONCILIATION_ATTENTION = "reconciliation.attention", "Reconciliation needs attention"


# Channels used when a shop has no NotificationRoute for the event type. E-mail is
# still filtered by the minimum severity (NOTIFICATION_EMAIL_MIN_SEVERITY by default).
DEFAULT_CHANNELS = {
    EventType.STOCK_ALERT_OPENED: (Channel.SLACK, Channel.EMAIL),
    EventType.STOCK_ALERT_RESOLVED: (Channel.SLACK, Channel.EMAIL),
    EventType.WEBHOOK_EVENT_DEAD: (Channel.SLACK, Channel.EMAIL),
    EventType.SHOP_CONNECTION_ERROR: (Channel.SLACK, Channel.EMAIL),
    EventType.SHOP_UNINSTALLED: (Channel.SLACK, Channel.EMAIL),
    EventType.RECONCILIATION_ATTENTION: (Channel.SLACK, Channel.EMAIL),
}
