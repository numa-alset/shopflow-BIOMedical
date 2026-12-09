# python manage.py replay_webhook_events --id 42
# python manage.py replay_webhook_events --all-dead --topic orders/create --dry-run
from django.core.management.base import BaseCommand, CommandError

from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus
from apps.shopify.services import webhook_events
from apps.shopify.services.webhook_events import StaleEventState


class Command(BaseCommand):
    help = (
        "Move dead webhook events back to pending with a fresh attempt budget. "
        "Fix the cause first, or they will die again."
    )

    def add_arguments(self, parser):
        parser.add_argument("--id", type=int, action="append", dest="ids", default=[],
                            help="Event ID to replay. Repeat for several.")
        parser.add_argument("--all-dead", action="store_true",
                            help="Replay every dead event matching the filters.")
        parser.add_argument("--topic", help="Only events with this topic (with --all-dead).")
        parser.add_argument("--shop-domain", help="Only events for this shop (with --all-dead).")
        parser.add_argument("--dry-run", action="store_true",
                            help="Show what would be replayed without changing anything.")

    def handle(self, *args, ids, all_dead, topic, shop_domain, dry_run, **options):
        if not ids and not all_dead:
            raise CommandError("Pass --id <event id> or --all-dead.")

        events = ShopifyWebhookEvent.objects.all()
        if ids:
            events = events.filter(pk__in=ids)
            found = {event.pk: event.status for event in events}
            missing = sorted(set(ids) - found.keys())
            not_dead = sorted(
                pk for pk, status in found.items() if status != WebhookEventStatus.DEAD
            )
            if missing:
                raise CommandError(f"Unknown event IDs: {missing}")
            if not_dead:
                raise CommandError(f"Only dead events can be replayed; not dead: {not_dead}")
        else:
            events = events.filter(status=WebhookEventStatus.DEAD)
        if topic:
            events = events.filter(topic=topic)
        if shop_domain:
            events = events.filter(shop__domain=shop_domain)

        events = list(events.order_by("received_at", "pk"))
        if dry_run:
            self.stdout.write(f"Dry run: {len(events)} dead event(s) would be replayed.")
            for event in events:
                self.stdout.write(f"  #{event.pk} {event.topic} ({event.attempts} attempts): "
                                  f"{event.last_error[:100]}")
            return

        replayed = 0
        for event in events:
            try:
                webhook_events.requeue(event)  # actor=None: run from the shell → "system"
                replayed += 1
            except StaleEventState:
                self.stdout.write(self.style.WARNING(f"#{event.pk} changed meanwhile, skipped"))

        self.stdout.write(self.style.SUCCESS(f"Replayed {replayed} dead event(s)."))
