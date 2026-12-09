# python manage.py refresh_stock_alerts --shop-id 1
# python manage.py refresh_stock_alerts --all
from django.core.management.base import BaseCommand, CommandError

from apps.inventory.alerts import refresh_shop_alerts
from apps.shops.models import Shop


class Command(BaseCommand):
    help = (
        "Open or resolve low-stock alerts for every variant with a minimum stock (V2-09). "
        "Run once after deploying alerts; afterwards they follow every stock change."
    )

    def add_arguments(self, parser):
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument("--shop-id", type=int, help="Only this active shop.")
        target.add_argument("--all", action="store_true", help="Every active shop.")

    def handle(self, *args, shop_id=None, all=False, **options):
        shops = Shop.objects.filter(is_active=True).order_by("pk")
        if shop_id is not None:
            shops = shops.filter(pk=shop_id)
            if not shops.exists():
                raise CommandError(f"Active shop {shop_id} does not exist.")
        for shop in shops:
            counts = refresh_shop_alerts(shop)
            self.stdout.write(
                f"{shop.domain}: opened {counts['opened']}, resolved {counts['resolved']}"
            )
