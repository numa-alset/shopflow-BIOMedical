"""Manual full order synchronization of one shop (V2-22)."""

from django.core.management.base import BaseCommand, CommandError

from apps.shopify.services.order_sync import run_manual_order_sync
from apps.shops.models import Shop


class Command(BaseCommand):
    help = "Synchronize orders from Shopify."

    def add_arguments(self, parser):
        parser.add_argument(
            "--shop-id",
            type=int,
            required=True,
            help="Synchronize the specified active shop.",
        )

    def handle(self, *args, **options):
        shop = Shop.objects.filter(pk=options["shop_id"], is_active=True).first()
        if shop is None:
            raise CommandError(f"Active shop {options['shop_id']} does not exist.")

        self.stdout.write(self.style.NOTICE("Starting Shopify order synchronization..."))
        try:
            stats = run_manual_order_sync(shop)
        except Exception as error:
            raise CommandError(f"Shopify order synchronization failed: {error}") from error

        self.stdout.write(self.style.SUCCESS("Synchronization completed."))
        for name in ("created", "updated", "skipped", "failed"):
            self.stdout.write(f"Orders {name}: {stats[f'orders_{name}']}")
        for failed in stats["failed_orders"]:
            self.stdout.write(self.style.WARNING(f"  {failed['order']}: {failed['error']}"))
