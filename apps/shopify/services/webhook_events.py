"""State changes for stored Shopify webhook events (V2-11).

Every status change goes through this module. Each change is one guarded
``UPDATE ... WHERE id = %s AND status = <expected>``:

- a transition that the lifecycle does not allow raises ``InvalidTransition``;
- a row that another worker changed since it was loaded raises
  ``StaleEventState`` instead of being silently overwritten.

Retry timing (backoff, attempt limits) is decided by the caller; this module
only records the outcome.

Workers take work with ``claim_due_events`` (V2-12): due rows are locked with
``SELECT ... FOR UPDATE SKIP LOCKED`` and moved to ``processing`` in one
transaction, so two workers never get the same event. An event left in
``processing`` by a crashed worker is claimed again once its lease
(``SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS``) has run out.
"""

from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from apps.common.redaction import redact
from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shopify.services import retry_policy

S = WebhookEventStatus

MAX_ERROR_LENGTH = 2000

ALLOWED_TRANSITIONS = {
    S.PENDING: {S.PROCESSING},
    S.RETRY: {S.PROCESSING},
    S.PROCESSING: {S.SUCCEEDED, S.RETRY, S.DEAD},
    S.DEAD: {S.PENDING},
    S.SUCCEEDED: set(),
}


class InvalidTransition(Exception):
    """The lifecycle does not allow this status change."""


class StaleEventState(Exception):
    """The event's status changed in the database since it was loaded."""


def _safe_error(error):
    """Error text fit for storage: secrets and customer emails removed, length capped."""
    text = redact(error)
    if len(text) <= MAX_ERROR_LENGTH:
        return text
    return text[: MAX_ERROR_LENGTH - 15] + "… [truncated]"


def _transition(event, new_status, **changes):
    current = event.status
    if new_status not in ALLOWED_TRANSITIONS.get(current, set()):
        raise InvalidTransition(f"Webhook event #{event.pk}: {current} → {new_status} not allowed")

    updated = ShopifyWebhookEvent.objects.filter(pk=event.pk, status=current).update(
        status=new_status, **changes
    )
    if not updated:
        raise StaleEventState(f"Webhook event #{event.pk} is no longer {current}")

    # Keep the caller's instance in sync without another query.
    refresh_fields = ["status", *changes]
    if any(hasattr(value, "resolve_expression") for value in changes.values()):
        event.refresh_from_db(fields=refresh_fields)
    else:
        event.status = new_status
        for field, value in changes.items():
            setattr(event, field, value)
    return event


def mark_processing(event):
    """Start an attempt: pending/retry → processing."""
    return _transition(
        event,
        S.PROCESSING,
        attempts=F("attempts") + 1,
        started_at=timezone.now(),
        next_attempt_at=None,
    )


def mark_succeeded(event):
    """processing → succeeded."""
    return _transition(
        event,
        S.SUCCEEDED,
        processed_at=timezone.now(),
        last_error="",
        next_attempt_at=None,
    )


def mark_retry(event, *, error, retry_at):
    """processing → retry, due again at ``retry_at``."""
    return _transition(event, S.RETRY, last_error=_safe_error(error), next_attempt_at=retry_at)


def mark_dead(event, *, error):
    """processing → dead. Never retried automatically."""
    return _transition(event, S.DEAD, last_error=_safe_error(error), next_attempt_at=None)


def requeue(event, *, actor=None):
    """dead → pending with a fresh attempt budget (manual replay).

    ``last_error`` is kept for context until the event succeeds. The replay is
    audited (V2-20); ``actor`` is the user who asked for it (None = system).
    """
    from apps.audit import services as audit

    before = {"status": event.status, "attempts": event.attempts}
    with transaction.atomic():
        _transition(event, S.PENDING, attempts=0, next_attempt_at=None)
        audit.record(
            audit.Action.WEBHOOK_EVENT_REPLAYED,
            actor=actor,
            shop=event.shop,
            entity=event,
            before=before,
            after={"status": event.status, "attempts": event.attempts, "topic": event.topic},
        )
        # Process it now instead of waiting for the sweeper (V2-15).
        from apps.shopify.services.webhook_dispatch import enqueue_event

        event_id = event.pk
        transaction.on_commit(lambda: enqueue_event(event_id))
    return event


def due_events(*, now=None, limit=10):
    """Events ready to process, oldest first: pending, or retry whose time has come."""
    now = now or timezone.now()
    due = Q(status=S.PENDING) | Q(status=S.RETRY, next_attempt_at__lte=now)
    return list(
        ShopifyWebhookEvent.objects.filter(due)
        .select_related("shop")
        .order_by("received_at", "pk")[:limit]
    )


def _lease_cutoff(now):
    return now - timedelta(seconds=settings.SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS)


def _due_filter(now):
    """Pending, a retry whose time has come, or processing past its lease (worker died)."""
    stuck = Q(status=S.PROCESSING) & (
        Q(started_at__lt=_lease_cutoff(now)) | Q(started_at__isnull=True)
    )
    return Q(status=S.PENDING) | Q(status=S.RETRY, next_attempt_at__lte=now) | stuck


def lockable_due_events(now):
    """Due events, row-locked, skipping rows another transaction already holds.

    Must be evaluated inside ``transaction.atomic()``. Due means: pending, a retry
    whose time has come, or processing past its lease (the worker died).
    """
    return (
        ShopifyWebhookEvent.objects.select_for_update(skip_locked=True)
        .filter(_due_filter(now))
        .order_by("received_at", "pk")
    )


def _reclaim(event, now):
    """processing (lease expired) → processing: a new attempt by this worker."""
    updated = ShopifyWebhookEvent.objects.filter(pk=event.pk, status=S.PROCESSING).update(
        attempts=F("attempts") + 1, started_at=now
    )
    if not updated:
        raise StaleEventState(f"Webhook event #{event.pk} is no longer processing")
    event.refresh_from_db(fields=["attempts", "started_at"])
    return event


def claim_due_events(*, limit=10, now=None):
    """Lock up to ``limit`` due events and move them to processing, oldest first.

    The rows are locked and updated in one transaction, so a concurrent worker
    skips them and picks other events instead.
    """
    now = now or timezone.now()
    with transaction.atomic():
        claimed = (_claim_locked(event, now) for event in lockable_due_events(now)[:limit])
        return [event for event in claimed if event is not None]


def claim_event(event_id, *, now=None):
    """Lock and claim one event if it is due (V2-15). Returns it, or None.

    None means: not due (succeeded, dead, a retry whose time hasn't come), locked by
    another worker right now, or gone. That is what makes a duplicate Celery message
    harmless: the second copy claims nothing and stops.
    """
    now = now or timezone.now()
    with transaction.atomic():
        event = lockable_due_events(now).filter(pk=event_id).first()
        if event is None:
            return None
        return _claim_locked(event, now)


def due_event_ids(*, now=None, grace_seconds=60, limit=500):
    """IDs of due events that may have no message on the way, oldest first (V2-15 sweeper).

    Events that only just arrived or only just became due are left out for
    ``grace_seconds``: their own message (receiver, retry alarm) is probably on its
    way. Not locked; whoever processes the event claims it first.
    """
    now = now or timezone.now()
    grace = now - timedelta(seconds=grace_seconds)
    return list(
        ShopifyWebhookEvent.objects.filter(_due_filter(now))
        .exclude(status=S.PENDING, received_at__gt=grace)
        .exclude(status=S.RETRY, next_attempt_at__gt=grace)
        .order_by("received_at", "pk")
        .values_list("pk", flat=True)[:limit]
    )


def _claim_locked(event, now):
    """Claim a due event whose row this transaction holds locked. None if it went dead."""
    if event.status == S.PROCESSING:
        if retry_policy.attempts_exhausted(event.attempts):
            # Crashed or timed out on its last attempt: stop here, or a
            # worker that dies on this event would loop forever.
            mark_dead(
                event,
                error=(
                    f"Abandoned in processing after {event.attempts} attempts "
                    "(worker crashed or exceeded the processing timeout). "
                    f"Last error: {event.last_error or 'none'}"
                ),
            )
            from apps.notifications.services import notify_webhook_dead

            notify_webhook_dead(event)
            return None
        return _reclaim(event, now)
    return mark_processing(event)
