
# manual Shopify product synchronization.

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.shops.models import Shop
from apps.shopify.services.product_sync import sync_products


class Command(BaseCommand):
    help = "Synchronize products and variants from Shopify."

    def add_arguments(self, parser):
        parser.add_argument(
            "--shop-id",
            type=int,
            help="Synchronize the specified active shop.",
        )

    def handle(self, *args, **options):
        shop_id = options["shop_id"]
        if shop_id is not None:
            try:
                shop = Shop.objects.get(pk=shop_id, is_active=True)
            except Shop.DoesNotExist as error:
                raise CommandError(
                    f"Active shop {shop_id} does not exist."
                ) from error
        else:
            configured_domain = settings.SHOPIFY_SHOP.strip().lower()
            if configured_domain and not configured_domain.endswith(
                ".myshopify.com"
            ):
                configured_domain = f"{configured_domain}.myshopify.com"
            shop = Shop.objects.filter(
                domain__iexact=configured_domain,
            ).first() if configured_domain else None
            if shop is not None and not shop.is_active:
                raise CommandError(
                    f"Shop {shop.domain} is inactive."
                )

        self.stdout.write(
            self.style.NOTICE("Starting Shopify product synchronization...")
        )

        try:
            result = sync_products(shop=shop)

            if not result.get("success"):
                raise CommandError("Shopify synchronization failed.")

            self.stdout.write("")
            self.stdout.write(
                self.style.SUCCESS("Synchronization completed successfully!")
            )

            self.stdout.write("-----------------------------------")
            self.stdout.write(
                f"Products created: {result['products_created']}"
            )
            self.stdout.write(
                f"Products updated: {result['products_updated']}"
            )
            self.stdout.write(
                f"Variants created: {result['variants_created']}"
            )
            self.stdout.write(
                f"Variants updated: {result['variants_updated']}"
            )
            self.stdout.write("-----------------------------------")

        except Exception as exc:
            raise CommandError(
                f"Shopify synchronization failed: {exc}"
            ) from exc