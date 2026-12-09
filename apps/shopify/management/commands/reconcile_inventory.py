# python manage.py reconcile_inventory --shop-id 1
# python manage.py reconcile_inventory --all
from django.core.management.base import BaseCommand, CommandError

from apps.inventory.models import ReconciliationRun
from apps.shopify.services.reconciliation import reconcile_inventory
from apps.shops.models import Shop


class Command(BaseCommand):
    help = (
        "Compare local stock with Shopify and fix the differences (V2-23). "
        "Shopify is the source of truth."
    )

    def add_arguments(self, parser):
        target = parser.add_mutually_exclusive_group(required=True)
        target.add_argument("--shop-id", type=int, help="Reconcile this active shop.")
        target.add_argument("--all", action="store_true", help="Reconcile every active shop.")

    def handle(self, *args, shop_id=None, all=False, **options):
        shops = Shop.objects.filter(is_active=True).order_by("pk")
        if shop_id is not None:
            shops = shops.filter(pk=shop_id)
            if not shops.exists():
                raise CommandError(f"Active shop {shop_id} does not exist.")

        failed = 0
        for shop in shops:
            run = reconcile_inventory(shop, trigger=ReconciliationRun.Trigger.MANUAL)
            line = (
                f"{shop.domain}: run #{run.pk} {run.status} in {run.duration_ms} ms — "
                f"checked {run.variants_checked}, fixed {run.variants_fixed}, "
                f"failed {run.variants_failed}, skipped {run.variants_skipped_recent}, "
                f"unknown {run.variants_unknown}, soft-deleted {run.products_soft_deleted} "
                f"product(s) / {run.variants_soft_deleted} variant(s)"
            )
            if run.status == ReconciliationRun.Status.FAILED:
                failed += 1
                self.stderr.write(self.style.ERROR(f"{line}\n  {run.error}"))
            else:
                self.stdout.write(self.style.SUCCESS(line))
            if run.attention_reason:
                self.stderr.write(self.style.WARNING(f"  Needs attention: {run.attention_reason}"))

        if failed:
            raise CommandError(f"{failed} reconciliation run(s) failed.")
