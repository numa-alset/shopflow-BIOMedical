# python manage.py process_shopify_webhooks --watch
import logging
import time

from django.core.management.base import BaseCommand
from django.db import transaction

from apps.shopify.models import WebhookEventStatus
from apps.shopify.services import retry_policy, webhook_events
from apps.shopify.webhooks.handlers import process_webhook_event

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Process due Shopify webhook events (pending, or retries whose time has come)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=10,
            help="Maximum number of events to process per cycle.",
        )

        parser.add_argument(
            "--watch",
            action="store_true",
            help="Keep running and check for new events continuously.",
        )

        parser.add_argument(
            "--interval",
            type=int,
            default=5,
            help="Seconds to wait between checks.",
        )

    def handle(self, *args, **options):
        limit = options["limit"]
        watch = options["watch"]
        interval = options["interval"]

        self.stdout.write(self.style.SUCCESS("Shopify webhook processor started."))

        try:
            while True:
                # Locks and moves them to processing; other workers skip these rows.
                events = webhook_events.claim_due_events(limit=limit)

                if events:
                    self.stdout.write(f"Claimed {len(events)} due webhook events.")

                for event in events:
                    self.process(event)

                if not watch:
                    break

                time.sleep(interval)

        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("Webhook processor stopped."))

    def process(self, event):
        """Run one claimed event. Its writes and `succeeded` commit together."""
        log_context = {
            "event_id": event.pk,
            "topic": event.topic,
            "attempt": event.attempts,
            "correlation_id": str(event.correlation_id),
        }

        try:
            with transaction.atomic():
                process_webhook_event(event)
                webhook_events.mark_succeeded(event)
        except Exception as error:
            # Everything the handler wrote was rolled back; the event is still processing.
            event.status = WebhookEventStatus.PROCESSING
            self.record_failure(event, error, log_context)
            return

        logger.info("Webhook event processed", extra=log_context)
        self.stdout.write(self.style.SUCCESS(f"Successfully processed event #{event.pk}"))

    def record_failure(self, event, error, log_context):
        if not retry_policy.is_retryable(error):
            webhook_events.mark_dead(event, error=error)
            logger.error("Webhook event failed permanently, moved to dead", extra=log_context)
            self.stdout.write(self.style.ERROR(f"Event #{event.pk} is dead (not retryable)"))
        elif retry_policy.attempts_exhausted(event.attempts):
            webhook_events.mark_dead(event, error=error)
            logger.error("Webhook event out of attempts, moved to dead", extra=log_context)
            self.stdout.write(
                self.style.ERROR(f"Event #{event.pk} is dead after {event.attempts} attempts")
            )
        else:
            retry_at = retry_policy.next_attempt_at(event.attempts)
            webhook_events.mark_retry(event, error=error, retry_at=retry_at)
            logger.warning("Webhook event failed, retry scheduled", extra=log_context)
            self.stdout.write(
                self.style.WARNING(f"Event #{event.pk} failed, retry at {retry_at:%H:%M:%S}")
            )
