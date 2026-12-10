"""Send "process webhook event N" messages to Celery (V2-15).

The database row is the outbox: the event is saved before any message is sent,
and the sweeper re-sends messages for events that should be moving. So sending
is best effort and never raises: if Redis is down, the request still succeeds
and the sweeper picks the event up later.
"""

import logging

from kombu.exceptions import OperationalError

logger = logging.getLogger(__name__)


def enqueue_event(event_id, eta=None):
    """Send the process message for ``event_id`` (at ``eta``, if given).

    Returns True when the message was handed to the broker. ``retry=False``: Celery
    would otherwise keep retrying the publish while Redis is unreachable, and a
    webhook request would hang until Shopify times out.
    """
    from apps.shopify.tasks import process_webhook_event_task  # tasks imports the worker

    try:
        process_webhook_event_task.apply_async((event_id,), eta=eta, retry=False)
    except OperationalError:
        logger.warning(
            "Celery broker unavailable; webhook event %s is left for the sweeper",
            event_id,
            extra={"event_id": event_id},
        )
        return False
    return True
