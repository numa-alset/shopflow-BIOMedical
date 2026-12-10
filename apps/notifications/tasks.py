"""Celery tasks for notifications (V2-18). Queue: ``notifications`` (routed by name)."""

import logging

from celery import shared_task

from apps.notifications import services

logger = logging.getLogger(__name__)


@shared_task(name="notifications.send_notification")
def send_notification_task(notification_id):
    """Send one notification. Safe to receive twice: the claim decides who sends.

    Retries follow the notification's own ``next_attempt_at`` (see services.send),
    not Celery's retry counter, so a provider outage never loops a worker.
    """
    return services.send(notification_id)


@shared_task(name="notifications.dispatch_due")
def dispatch_due_notifications():
    """Beat, every 60 s: collect alert/reconciliation outboxes, re-send lost messages."""
    result = services.dispatch_due()
    if result["collected"] or result["requeued"]:
        logger.info(
            "Notifications dispatched: %s collected, %s re-sent",
            result["collected"], result["requeued"],
        )
    return result
