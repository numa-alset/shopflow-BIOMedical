"""Run one claimed webhook event (V2-15).

Shared by the Celery task (``shopify.process_webhook_event``) and the fallback
``process_shopify_webhooks`` command, so an event is processed the same way
whichever path picked it up.

The event must already be claimed (status ``processing``, see
``webhook_events.claim_event`` / ``claim_due_events``). Its handler writes and
``succeeded`` commit together; on failure everything the handler wrote is
rolled back and V2-13's retry policy decides: ``retry`` (with a message
scheduled for ``next_attempt_at``) or ``dead``.
"""

import logging
import time

import sentry_sdk
from django.db import transaction

from apps.common import metrics, tracing
from apps.common.log_context import bind_log_context
from apps.notifications.services import notify_webhook_dead
from apps.shopify.models import WebhookEventStatus
from apps.shopify.services import retry_policy, webhook_events
from apps.shopify.services.webhook_dispatch import enqueue_event
from apps.shopify.webhooks.handlers import process_webhook_event

logger = logging.getLogger(__name__)

SUCCEEDED = "succeeded"
RETRY = "retry"
DEAD = "dead"


def run_claimed_event(event):
    """Process one claimed event. Returns "succeeded", "retry" or "dead"; never raises
    for handler errors.

    Every log line written while it runs (handlers and services included) carries the
    event context (V2-17), and Sentry events are tagged with it (V2-28).
    """
    context = {
        "event_id": event.pk,
        "webhook_id": event.webhook_id,
        "shop_id": event.shop_id,
        "topic": event.topic,
        "attempt": event.attempts,
        "correlation_id": str(event.correlation_id),
    }
    started = time.monotonic()

    with (
        bind_log_context(**context),
        sentry_sdk.new_scope() as scope,
        tracing.span("webhook.process", **context) as current_span,
    ):
        for key in ("event_id", "shop_id", "topic", "attempt"):
            scope.set_tag(key, context[key])
        scope.set_tag("correlation_id", context["correlation_id"])
        try:
            with transaction.atomic():
                process_webhook_event(event)
                webhook_events.mark_succeeded(event)
        except Exception as error:
            # Everything the handler wrote was rolled back; the event is still processing.
            event.status = WebhookEventStatus.PROCESSING
            outcome = record_failure(event, error, started)
            current_span.set_attribute("shopflow.outcome", outcome)
            return outcome

        current_span.set_attribute("shopflow.outcome", SUCCEEDED)
        _observe(event, SUCCEEDED, started)
        logger.info(
            "Webhook event processed",
            extra={"outcome": SUCCEEDED, "duration_ms": _elapsed_ms(started)},
        )
    return SUCCEEDED


def record_failure(event, error, started):
    """Apply V2-13's policy to a failed attempt. Returns "retry" or "dead"."""
    timing = {"duration_ms": _elapsed_ms(started), "error_type": type(error).__name__}
    if not retry_policy.is_retryable(error):
        webhook_events.mark_dead(event, error=error)
        sentry_sdk.capture_exception(error)
        notify_webhook_dead(event)
        _observe(event, DEAD, started)
        logger.error(
            "Webhook event failed permanently, moved to dead",
            extra={"outcome": DEAD, **timing},
        )
        return DEAD

    if retry_policy.attempts_exhausted(event.attempts):
        webhook_events.mark_dead(event, error=error)
        sentry_sdk.capture_exception(error)
        notify_webhook_dead(event)
        _observe(event, DEAD, started)
        logger.error(
            "Webhook event out of attempts, moved to dead",
            extra={"outcome": DEAD, **timing},
        )
        return DEAD

    retry_at = retry_policy.next_attempt_at(event.attempts)
    webhook_events.mark_retry(event, error=error, retry_at=retry_at)
    schedule_retry(event.pk, retry_at)
    _observe(event, RETRY, started)
    logger.warning(
        "Webhook event failed, retry scheduled",
        extra={"outcome": RETRY, "retry_at": retry_at.isoformat(), **timing},
    )
    return RETRY


def schedule_retry(event_id, retry_at):
    """Send the next attempt's message for ``retry_at``, once the retry status is saved.

    Celery is only the alarm clock: V2-13 chose the time. If the message is lost (or
    arrives a little early and finds the event not due yet), the sweeper sends it again.
    """
    transaction.on_commit(lambda: enqueue_event(event_id, eta=retry_at))


def _observe(event, outcome, started):
    """Count the attempt and its duration (V2-21). Never raises."""
    try:
        metrics.WEBHOOKS_PROCESSED.labels(topic=event.topic, outcome=outcome).inc()
        metrics.WEBHOOK_PROCESSING_SECONDS.labels(topic=event.topic).observe(
            time.monotonic() - started
        )
    except Exception:  # pragma: no cover
        logger.debug("metrics update failed", exc_info=True)


def _elapsed_ms(started):
    return round((time.monotonic() - started) * 1000, 1)
