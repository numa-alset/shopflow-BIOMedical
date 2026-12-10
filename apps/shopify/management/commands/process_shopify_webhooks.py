# python manage.py process_shopify_webhooks --watch
# Fallback only (V2-15): Celery processes webhooks normally. Both paths claim events the
# same way (V2-12), so running this next to Celery never processes an event twice.
import time

from django.core.management.base import BaseCommand

from apps.shopify.services import webhook_events
from apps.shopify.services.webhook_worker import DEAD, RETRY, run_claimed_event


class Command(BaseCommand):
    help = (
        "Fallback when Celery is unavailable: process due Shopify webhook events "
        "(pending, retries whose time has come) in a loop. Safe to run next to Celery workers."
    )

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
                    self.report(event, run_claimed_event(event))

                if not watch:
                    break

                time.sleep(interval)

        except KeyboardInterrupt:
            self.stdout.write(self.style.WARNING("Webhook processor stopped."))

    def report(self, event, outcome):
        if outcome == DEAD:
            self.stdout.write(self.style.ERROR(f"Event #{event.pk} is dead"))
        elif outcome == RETRY:
            retry_at = f"{event.next_attempt_at:%H:%M:%S}"
            self.stdout.write(self.style.WARNING(f"Event #{event.pk} failed, retry at {retry_at}"))
        else:
            self.stdout.write(self.style.SUCCESS(f"Successfully processed event #{event.pk}"))
