"""Load the sample data from the assignment so the ERP can be demoed offline.

    python manage.py seed_demo_data --username demo --password '...'

Idempotent: running it again updates the same rows instead of duplicating them.
Uses the same ProductSyncService as the real Shopify sync, with an in-memory
product source instead of the GraphQL API.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import transaction

from apps.products.models import ProductVariant
from apps.shopify.services.product_sync import ProductSyncService
from apps.shops.models import Shop, ShopMembership

# (SKU, product title, stock, minimum stock or None = "Nicht definiert")
SAMPLE_VARIANTS = [
    ("NL-ZELT-2P", "Zelt Fjell 2P", 18, 15, "249.00"),
    ("NL-LAMPE-01", "Stirnlampe Polar", 40, 20, "39.90"),
    ("NL-FLASCHE-75", "Trinkflasche 750 ml", 3, 50, "19.90"),
    ("NL-KOCHER-X", "Gaskocher Mini", 8, None, "29.90"),
]


class _StaticProductSource:
    """Stands in for ShopifyProductService; returns Shopify-shaped products."""

    def __init__(self, products):
        self._products = products

    def get_products(self):
        return self._products


def sample_shopify_products():
    products = []
    for index, (sku, title, stock, _minimum, price) in enumerate(SAMPLE_VARIANTS, start=1):
        products.append({
            "id": f"gid://shopify/Product/{1000 + index}",
            "title": title,
            "handle": sku.lower(),
            "status": "ACTIVE",
            "variants": [{
                "id": f"gid://shopify/ProductVariant/{2000 + index}",
                "title": "Default",
                "sku": sku,
                "price": price,
                "inventoryQuantity": stock,
                "inventoryItem": {"id": f"gid://shopify/InventoryItem/{3000 + index}"},
            }],
        })
    return products


class Command(BaseCommand):
    help = "Create a demo shop with the Nordlicht Supply sample products."

    def add_arguments(self, parser):
        parser.add_argument("--domain", default="nordlicht-supply")
        parser.add_argument("--username", help="Create/attach this user as shop owner.")
        parser.add_argument("--password", help="Password for a newly created user.")

    @transaction.atomic
    def handle(self, *args, **options):
        shop, _ = Shop.objects.get_or_create(
            domain=_normalize(options["domain"]),
            defaults={"name": "Nordlicht Supply"},
        )

        stats = ProductSyncService(
            product_service=_StaticProductSource(sample_shopify_products()),
            shop=shop,
        ).sync_products()

        # Minimum stock is ERP-owned data, so it is set here, not by the sync.
        for sku, _title, _stock, minimum, _price in SAMPLE_VARIANTS:
            ProductVariant.objects.filter(shop=shop, sku=sku).update(minimum_stock=minimum)

        if options["username"]:
            user, created = get_user_model().objects.get_or_create(username=options["username"])
            if created:
                if not options["password"]:
                    raise SystemExit("--password is required when creating a new user.")
                user.set_password(options["password"])
                user.save()
            ShopMembership.objects.get_or_create(
                user=user, shop=shop, defaults={"role": ShopMembership.Role.OWNER}
            )

        self.stdout.write(
            self.style.SUCCESS(f"Demo shop {shop.domain} (id={shop.pk}) ready: {stats}")
        )


def _normalize(domain):
    from apps.shops.domain import normalize_shop_domain
    return normalize_shop_domain(domain)
