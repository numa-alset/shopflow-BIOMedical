# python manage.py sync_webhook_subscriptions --shop-id 1
# python manage.py sync_webhook_subscriptions --all
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError

from apps.shopify.client import ShopifyAPIError
from apps.shopify.services.webhook_subscriptions import sync_subscriptions
from apps.shops.models import Shop


class Command(BaseCommand):
    help = (
        "Make each shop's Shopify webhook subscriptions match the required topics: "
        "create missing ones, fix wrong URLs, delete stale ones (V2-16)."
    )

    def add_arguments(self, parser):
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument("--shop-id", type=int, help="Sync this active shop.")
        target.add_argument("--all", action="store_true", help="Sync every active shop.")

    def handle(self, *args, shop_id=None, all=False, **options):
        shops = Shop.objects.filter(is_active=True).order_by("pk")
        if shop_id is not None:
            shops = shops.filter(pk=shop_id)
            if not shops.exists():
                raise CommandError(f"Active shop {shop_id} does not exist.")

        failed = 0
        for shop in shops:
            try:
                summary = sync_subscriptions(shop)
            except (ShopifyAPIError, ImproperlyConfigured) as error:
                failed += 1
                self.stderr.write(self.style.ERROR(f"{shop.domain}: {error}"))
                continue

            self.stdout.write(
                f"{shop.domain}: created {summary['created'] or '-'}, "
                f"updated {summary['updated'] or '-'}, deleted {summary['deleted'] or '-'}, "
                f"unchanged {len(summary['unchanged'])}"
            )
            for topic, message in summary["errors"].items():
                failed += 1
                self.stderr.write(self.style.ERROR(f"{shop.domain} {topic}: {message}"))

        if failed:
            raise CommandError(f"Webhook subscription sync finished with {failed} error(s).")
        self.stdout.write(self.style.SUCCESS("Webhook subscriptions are in sync."))
