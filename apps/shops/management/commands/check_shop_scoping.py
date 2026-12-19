"""Fail when shop-scoped rows have no shop (V2-37).

The ``shop`` foreign keys are still nullable for rows from before V2-04. Every
writer sets a shop today, so a production database must have none: a row
without a shop is invisible to every store (and the legacy uniqueness rules
apply to it). Run after each deployment; exits 1 when it finds any.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.inventory.models import InventoryAlert, InventoryMovement
from apps.orders.models import Order
from apps.products.models import Product, ProductVariant
from apps.shopify.constants import SHOP_REDACT_TOPIC
from apps.shopify.models import ShopifyWebhookEvent

SCOPED_MODELS = (
    Product,
    ProductVariant,
    Order,
    InventoryMovement,
    InventoryAlert,
    ShopifyWebhookEvent,
)


class Command(BaseCommand):
    help = "Check that every shop-scoped row belongs to a shop."

    def handle(self, *args, **options):
        problems = []
        for model in SCOPED_MODELS:
            rows = model.objects.filter(shop__isnull=True)
            if model is ShopifyWebhookEvent:
                # A processed shop/redact is detached on purpose: its shop was deleted.
                rows = rows.exclude(topic=SHOP_REDACT_TOPIC)
            missing = rows.count()
            if missing:
                problems.append(f"{model._meta.label}: {missing} row(s) without a shop")
        if problems:
            raise CommandError("Rows without a shop found:\n  " + "\n  ".join(problems))
        self.stdout.write(self.style.SUCCESS("Every shop-scoped row belongs to a shop."))
