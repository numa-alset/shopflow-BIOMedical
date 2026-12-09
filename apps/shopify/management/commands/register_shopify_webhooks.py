from django.core.management import call_command
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Deprecated: use sync_webhook_subscriptions (V2-16). Kept as an alias."

    def add_arguments(self, parser):
        parser.add_argument("--shop-id", type=int, required=True)

    def handle(self, *args, shop_id, **options):
        self.stderr.write(
            self.style.WARNING(
                "register_shopify_webhooks is deprecated; use sync_webhook_subscriptions."
            )
        )
        call_command(
            "sync_webhook_subscriptions",
            shop_id=shop_id,
            stdout=self.stdout,
            stderr=self.stderr,
        )
