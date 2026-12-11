
# manual Shopify order synchronization.

from django.core.management.base import BaseCommand, CommandError

from apps.shopify.services.order_sync import sync_orders


class Command(BaseCommand):
    help = "Synchronize orders from Shopify."

    def handle(self, *args, **options):
        self.stdout.write(
            self.style.NOTICE("Starting Shopify order synchronization...")
        )

        try:
            result = sync_orders()

            if not result.get("success"):
                raise CommandError("Shopify synchronization failed.")

            self.stdout.write("")
            self.stdout.write(
                self.style.SUCCESS("Synchronization completed successfully!")
            )

            self.stdout.write("-----------------------------------")
            self.stdout.write(
                f"Orders created: {result['orders_created']}"
            )
            self.stdout.write(
                f"Orders already synced: {result['orders_skipped']}"
            )
            self.stdout.write(
                f"Orders failed validation: {result['orders_failed']}"
            )
            self.stdout.write("-----------------------------------")

        except Exception as exc:
            raise CommandError(
                f"Shopify synchronization failed: {exc}"
            ) from exc
