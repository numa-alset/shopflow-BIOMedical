"""Create, route and send notifications (V2-18).

Flow::

    something happens ──► notify()  ── one Notification row per routed channel
                                       (same transaction as the change; dedupe key)
                          on commit ─► Celery "notifications.send_notification"
                                       claim → notifier.send() → sent | retry | failed
    Beat, every 60 s ───► dispatch_due(): collect the stock-alert and reconciliation
                          outboxes, re-send messages that lost theirs

A Slack or SMTP outage only delays messages: ``notify()`` writes rows and never
talks to a provider, and ``safe_notify()`` keeps even a database problem in the
notification code away from webhook processing.
"""

import logging
import random
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.common import metrics, tracing
from apps.common.redaction import redact
from apps.notifications.events import DEFAULT_CHANNELS, Channel, EventType, Severity, at_least
from apps.notifications.models import Notification, NotificationRoute
from apps.notifications.notifiers import (
    NoRecipients,
    PermanentNotifierError,
    RetryableNotifierError,
    get_notifier,
)

logger = logging.getLogger(__name__)

S = Notification.Status
MAX_ERROR_LENGTH = 1000
SENT, RETRY, FAILED, SKIPPED_STATUS = "sent", "retry", "failed", "skipped"
NOT_CLAIMED = "not_claimed"


# --------------------------------------------------------------------------- routing
def route_for(shop, event_type):
    """``(slack_enabled, email_enabled, email_min_severity)`` for one shop and event type."""
    route = NotificationRoute.objects.filter(shop=shop, event_type=event_type).first()
    if route is not None:
        return route.slack_enabled, route.email_enabled, route.email_min_severity
    defaults = DEFAULT_CHANNELS.get(event_type, ())
    return (
        Channel.SLACK in defaults,
        Channel.EMAIL in defaults,
        settings.NOTIFICATION_EMAIL_MIN_SEVERITY,
    )


def resolve_channels(shop, event_type, severity):
    """Channels a notification goes to. A channel that isn't configured (no Slack URL)
    is left out, so no row waits forever for a provider that doesn't exist."""
    slack, email, email_min = route_for(shop, event_type)
    channels = []
    if slack and get_notifier(Channel.SLACK).is_configured():
        channels.append(Channel.SLACK)
    if email and at_least(severity, email_min) and get_notifier(Channel.EMAIL).is_configured():
        channels.append(Channel.EMAIL)
    return channels


def set_route(shop, event_type, *, slack_enabled, email_enabled, email_min_severity, actor=None):
    """Create or change a shop's route for ``event_type``. Audited (V2-20)."""
    from apps.audit import services as audit

    EventType(event_type)  # ValueError for an unknown type
    Severity(email_min_severity)
    with transaction.atomic():
        route = (
            NotificationRoute.objects.select_for_update()
            .filter(shop=shop, event_type=event_type)
            .first()
        )
        before = None if route is None else _route_state(route)
        if route is None:
            route = NotificationRoute(shop=shop, event_type=event_type)
        route.slack_enabled = slack_enabled
        route.email_enabled = email_enabled
        route.email_min_severity = email_min_severity
        route.save()
        audit.record(
            audit.Action.NOTIFICATION_ROUTING_CHANGED,
            actor=actor,
            shop=shop,
            entity=route,
            before=before,
            after=_route_state(route),
        )
    return route


def _route_state(route):
    return {
        "event_type": route.event_type,
        "slack_enabled": route.slack_enabled,
        "email_enabled": route.email_enabled,
        "email_min_severity": route.email_min_severity,
    }


# --------------------------------------------------------------------------- creating
def notify(*, shop, event_type, severity, title, body, dedupe_key, context=None):
    """Queue a notification for every routed channel. Returns the new rows.

    Call it inside the transaction of the change it reports: the rows commit or roll
    back with it, and the send messages go out only after the commit. A second call
    with the same ``dedupe_key`` creates nothing.
    """
    created = []
    for channel in resolve_channels(shop, event_type, severity):
        notification, was_created = Notification.objects.get_or_create(
            channel=channel,
            dedupe_key=dedupe_key[:200],
            defaults={
                "shop": shop,
                "event_type": event_type,
                "severity": severity,
                "title": redact(title)[:200],
                "body": redact(body),
                "context": context or {},
            },
        )
        if was_created:
            created.append(notification)
    for notification in created:
        notification_id = notification.pk
        transaction.on_commit(lambda nid=notification_id: enqueue_send(nid))
    if created:
        logger.info(
            "Notification queued: %s for %s channel(s)",
            event_type,
            len(created),
            extra={"shop_id": shop.pk, "event_type": event_type},
        )
    return created


def safe_notify(**kwargs):
    """``notify()`` that can never break the caller (webhook processing, uninstall).

    Runs in a savepoint: if anything in the notification code fails, only the
    notification is lost (and logged), never the caller's own change.
    """
    try:
        with transaction.atomic():
            return notify(**kwargs)
    except Exception:
        logger.exception(
            "Could not queue notification %s", kwargs.get("event_type"),
            extra={"event_type": kwargs.get("event_type")},
        )
        return []


def enqueue_send(notification_id, eta=None):
    """Hand "send notification N" to Celery. Never raises: the sweeper re-sends."""
    from kombu.exceptions import OperationalError

    from apps.notifications.tasks import send_notification_task

    try:
        send_notification_task.apply_async((notification_id,), eta=eta, retry=False)
    except OperationalError:
        logger.warning(
            "Celery broker unavailable; notification %s is left for the sweeper",
            notification_id,
            extra={"notification_id": notification_id},
        )
        return False
    return True


# --------------------------------------------------------------------------- sending
def claim(notification_id, now=None):
    """Take a due, pending notification for sending, or return None.

    ``attempts`` goes up and ``next_attempt_at`` moves one lease ahead, so the sweeper
    leaves it alone while it is being sent but picks it up if the worker dies.
    """
    now = now or timezone.now()
    with transaction.atomic():
        notification = (
            Notification.objects.select_for_update(skip_locked=True)
            .select_related("shop")
            .filter(pk=notification_id, status=S.PENDING)
            .filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
            .first()
        )
        if notification is None:
            return None
        notification.attempts += 1
        notification.next_attempt_at = now + timedelta(
            seconds=settings.NOTIFICATION_SEND_LEASE_SECONDS
        )
        notification.save(update_fields=["attempts", "next_attempt_at", "updated_at"])
    return notification


def retry_delay(attempt):
    """Seconds to wait after failed attempt ``attempt`` (1-based): exponential, jittered."""
    base = settings.NOTIFICATION_RETRY_BASE_SECONDS
    cap = settings.NOTIFICATION_RETRY_MAX_SECONDS
    full = min(base * 2 ** max(attempt - 1, 0), cap)
    return random.uniform(full / 2, full)


def send(notification_id, now=None):
    """Claim and send one notification. Returns sent / retry / failed / skipped /
    not_claimed. Never raises for provider errors."""
    notification = claim(notification_id, now=now)
    if notification is None:
        return NOT_CLAIMED
    with tracing.span(
        "notification.send",
        notification_id=notification.pk,
        shop_id=notification.shop_id,
        channel=notification.channel,
        event_type=notification.event_type,
        attempt=notification.attempts,
    ) as current_span:
        outcome = _send_claimed(notification, now=now)
        current_span.set_attribute("shopflow.outcome", outcome)
    metrics.safe_inc(metrics.NOTIFICATIONS_SENT, channel=notification.channel, outcome=outcome)
    return outcome


def _send_claimed(notification, now=None):
    log_extra = {
        "notification_id": notification.pk,
        "shop_id": notification.shop_id,
        "channel": notification.channel,
        "event_type": notification.event_type,
        "attempt": notification.attempts,
    }
    try:
        recipients = get_notifier(notification.channel).send(notification)
    except NoRecipients as error:
        _finish(notification, S.SKIPPED, error=error)
        logger.info("Notification skipped: %s", error, extra=log_extra)
        return SKIPPED_STATUS
    except PermanentNotifierError as error:
        _finish(notification, S.FAILED, error=error)
        logger.error("Notification failed permanently: %s", redact(error), extra=log_extra)
        return FAILED
    except RetryableNotifierError as error:
        return _retry_or_fail(notification, error, log_extra, now=now)
    except Exception as error:  # a bug in a notifier must not loop forever either
        return _retry_or_fail(notification, error, log_extra, now=now)

    _finish(notification, S.SENT, recipients=recipients)
    logger.info("Notification sent", extra=log_extra)
    return SENT


def _retry_or_fail(notification, error, log_extra, now=None):
    if notification.attempts >= settings.NOTIFICATION_MAX_ATTEMPTS:
        _finish(notification, S.FAILED, error=error)
        logger.error("Notification out of attempts, failed: %s", redact(error), extra=log_extra)
        return FAILED
    retry_at = (now or timezone.now()) + timedelta(seconds=retry_delay(notification.attempts))
    Notification.objects.filter(pk=notification.pk, status=S.PENDING).update(
        next_attempt_at=retry_at, last_error=_safe_error(error), updated_at=timezone.now()
    )
    logger.warning("Notification will be retried: %s", redact(error), extra=log_extra)
    enqueue_send(notification.pk, eta=retry_at)
    return RETRY


def _finish(notification, status, *, error=None, recipients=None):
    now = timezone.now()
    changes = {"status": status, "next_attempt_at": None, "updated_at": now}
    if status == S.SENT:
        changes.update(sent_at=now, last_error="", recipients=recipients or [])
    if error is not None:
        changes["last_error"] = _safe_error(error)
    Notification.objects.filter(pk=notification.pk, status=S.PENDING).update(**changes)
    for field, value in changes.items():
        setattr(notification, field, value)


def _safe_error(error):
    return redact(error)[:MAX_ERROR_LENGTH]


def resend(notification, *, actor=None):
    """failed/skipped → pending with a fresh attempt budget (V2-19). Audited."""
    from apps.audit import services as audit

    with transaction.atomic():
        before = {"status": notification.status, "attempts": notification.attempts}
        updated = Notification.objects.filter(
            pk=notification.pk, status__in=(S.FAILED, S.SKIPPED)
        ).update(status=S.PENDING, attempts=0, next_attempt_at=None, updated_at=timezone.now())
        if not updated:
            raise ValueError("Only failed or skipped notifications can be resent.")
        notification.refresh_from_db()
        audit.record(
            audit.Action.NOTIFICATION_RESENT,
            actor=actor,
            shop=notification.shop,
            entity=notification,
            before=before,
            after={"status": notification.status, "attempts": 0},
        )
        notification_id = notification.pk
        transaction.on_commit(lambda: enqueue_send(notification_id))
    return notification


# --------------------------------------------------------------------------- sweeper
def due_notification_ids(now=None, limit=500):
    """Pending notifications that should be moving but may have lost their message."""
    now = now or timezone.now()
    grace = now - timedelta(seconds=60)
    return list(
        Notification.objects.filter(status=S.PENDING)
        .filter(
            Q(next_attempt_at__isnull=True, created_at__lte=grace)
            | Q(next_attempt_at__lte=now)
        )
        .order_by("created_at")
        .values_list("pk", flat=True)[:limit]
    )


def dispatch_due(now=None):
    """Beat job (every 60 s): collect the outboxes, then re-send lost messages."""
    collected = collect_stock_alerts() + collect_reconciliation_runs()
    ids = due_notification_ids(now=now)
    for notification_id in ids:
        enqueue_send(notification_id)
    return {"collected": collected, "requeued": len(ids)}


# --------------------------------------------------------------------------- producers
def collect_stock_alerts(limit=200):
    """Turn V2-09's alert outbox into notifications. Each alert message once."""
    from apps.inventory import alerts as alert_service

    count = 0
    for alert in alert_service.pending_open_notifications()[:limit]:
        with transaction.atomic():
            if alert_service.mark_alert_notified(alert):
                notify_stock_alert(alert, resolved=False)
                count += 1
    for alert in alert_service.pending_resolution_notifications()[:limit]:
        with transaction.atomic():
            if alert_service.mark_alert_notified(alert, resolution=True):
                notify_stock_alert(alert, resolved=True)
                count += 1
    return count


def notify_stock_alert(alert, *, resolved):
    from apps.inventory.models import InventoryAlert

    Kind = InventoryAlert.Kind
    variant = alert.variant
    product = variant.product
    name = f"{product.name} ({variant.sku or variant.shopify_variant_id})"
    # (opened title, resolved title, "no longer ..." wording, severity when opened)
    wording = {
        Kind.OVERSOLD: ("Oversold", "No longer oversold", "oversold", Severity.CRITICAL),
        Kind.OUT_OF_STOCK: ("Out of stock", "Back in stock", "out of stock", Severity.CRITICAL),
        Kind.LOW_STOCK: ("Low stock", "Stock back to normal", "low on stock", Severity.WARNING),
    }
    opened_title, resolved_title, state, severity = wording.get(alert.kind, wording[Kind.LOW_STOCK])
    if resolved:
        quantity = alert.quantity_at_resolution
        return notify(
            shop=alert.shop,
            event_type=EventType.STOCK_ALERT_RESOLVED,
            severity=Severity.INFO,
            title=f"{resolved_title}: {name}",
            body=(
                f"{name} is no longer {state}. "
                f"Stock now: {quantity if quantity is not None else 'n/a'} "
                f"(minimum {alert.threshold})."
            ),
            dedupe_key=f"stock_alert:{alert.pk}:resolved",
            context={"alert_id": alert.pk, "variant_id": variant.pk, "kind": alert.kind},
        )
    if alert.kind == Kind.OVERSOLD:
        body = (
            f"{name} is oversold: stock is {alert.quantity_at_trigger}, so "
            f"{abs(alert.quantity_at_trigger)} unit(s) were sold that are not in stock."
        )
    else:
        body = f"{name} has {alert.quantity_at_trigger} in stock, minimum is {alert.threshold}."
    return notify(
        shop=alert.shop,
        event_type=EventType.STOCK_ALERT_OPENED,
        severity=severity,
        title=f"{opened_title}: {name}",
        body=body,
        dedupe_key=f"stock_alert:{alert.pk}:opened",
        context={"alert_id": alert.pk, "variant_id": variant.pk, "kind": alert.kind},
    )


def collect_reconciliation_runs(limit=100):
    """Runs with an ``attention_reason`` (V2-23) that nobody was told about yet."""
    from apps.inventory.models import ReconciliationRun

    count = 0
    runs = (
        ReconciliationRun.objects.filter(notified_at__isnull=True)
        .exclude(attention_reason="")
        .select_related("shop")
        .order_by("started_at")[:limit]
    )
    for run in runs:
        with transaction.atomic():
            claimed = ReconciliationRun.objects.filter(
                pk=run.pk, notified_at__isnull=True
            ).update(notified_at=timezone.now())
            if not claimed:
                continue
            failed = run.status == ReconciliationRun.Status.FAILED
            notify(
                shop=run.shop,
                event_type=EventType.RECONCILIATION_ATTENTION,
                severity=Severity.CRITICAL if failed else Severity.WARNING,
                title=f"Inventory reconciliation needs attention: {run.shop.name}",
                body=(
                    f"{run.attention_reason}\n"
                    f"Run #{run.pk} ({run.trigger}, {run.status}): checked {run.variants_checked}, "
                    f"fixed {run.variants_fixed}, failed {run.variants_failed}."
                    + (f"\nError: {run.error}" if run.error else "")
                ),
                dedupe_key=f"reconciliation_run:{run.pk}",
                context={"reconciliation_run_id": run.pk},
            )
            count += 1
    return count


def notify_webhook_dead(event):
    """A webhook event went to ``dead`` (V2-13). Called by the worker; never raises."""
    if event.shop_id is None:
        return []
    return safe_notify(
        shop=event.shop,
        event_type=EventType.WEBHOOK_EVENT_DEAD,
        severity=Severity.CRITICAL,
        title=f"Webhook failed permanently: {event.topic}",
        body=(
            f"Event #{event.pk} ({event.topic}) failed after {event.attempts} attempt(s) "
            f"and was moved to dead.\n"
            f"Error: {event.last_error or 'n/a'}\n"
            f"Correlation ID: {event.correlation_id}\n"
            "After fixing the cause, replay it in the admin or with "
            f"`manage.py replay_webhook_events --id {event.pk}`."
        ),
        # One message per trip to dead: a replayed event that dies again is new news.
        dedupe_key=f"webhook_event:{event.pk}:dead:{timezone.now().isoformat()}",
        context={"webhook_event_id": event.pk, "topic": event.topic},
    )


def notify_shop_connection_error(shop, error):
    """Test connection failed. At most one message per shop per day."""
    return safe_notify(
        shop=shop,
        event_type=EventType.SHOP_CONNECTION_ERROR,
        severity=Severity.WARNING,
        title=f"Shopify connection error: {shop.name}",
        body=(
            f"ShopFlow could not reach Shopify for {shop.domain}.\n"
            f"Error: {redact(error)[:500]}\n"
            "Check the app credentials, then use Test connection."
        ),
        dedupe_key=f"shop:{shop.pk}:connection_error:{timezone.now().date().isoformat()}",
        context={"shop_id": shop.pk},
    )


def notify_shop_uninstalled(shop):
    return safe_notify(
        shop=shop,
        event_type=EventType.SHOP_UNINSTALLED,
        severity=Severity.CRITICAL,
        title=f"App uninstalled: {shop.name}",
        body=(
            f"The ShopFlow app was uninstalled from {shop.domain}. The shop is now inactive: "
            "webhooks are rejected and stock is no longer synced. Synced data is kept until "
            "Shopify sends shop/redact (about 48 hours). To reconnect, reinstall the app, "
            "reactivate the shop in the admin and use Test connection."
        ),
        dedupe_key=f"shop:{shop.pk}:uninstalled:{timezone.now().isoformat()}",
        context={"shop_id": shop.pk},
    )
