from django.core.management.base import BaseCommand, CommandError

from apps.shopify.services.webhook_registration import (
    ShopifyWebhookRegistrationService,
)
from apps.shops.models import Shop


class Command(BaseCommand):

    help = "Register Shopify webhook subscriptions."

    def add_arguments(self, parser):
        parser.add_argument(
            "--shop-id",
            type=int,
            required=True,
            help="Register webhooks for the specified active shop.",
        )

    def handle(self, *args, **options):
        shop_id = options["shop_id"]
        try:
            shop = Shop.objects.get(pk=shop_id, is_active=True)
        except Shop.DoesNotExist as error:
            raise CommandError(
                f"Active shop {shop_id} does not exist."
            ) from error
        self.stdout.write(
            self.style.NOTICE(
                "Registering Shopify webhook subscriptions..."
            )
        )

        try:
            service = ShopifyWebhookRegistrationService(shop=shop)

            subscriptions = service.register_all_webhooks()

            for subscription in subscriptions:
                self.stdout.write(
                    self.style.SUCCESS(
                        f"Registered: {subscription['topic']} "
                        f"({subscription['id']})"
                    )
                )

            self.stdout.write(
                self.style.SUCCESS(
                    f"\nSuccessfully registered {len(subscriptions)} webhooks."
                )
            )

        except Exception as exc:
            raise CommandError(
                f"Webhook registration failed: {exc}"
            ) from exc
