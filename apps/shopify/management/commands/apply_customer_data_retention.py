# python manage.py apply_customer_data_retention [--days 365] [--dry-run]
# Runs daily from Celery Beat (04:00 UTC, shopify.apply_customer_data_retention);
# the command is for manual and dry runs.
from django.core.management.base import BaseCommand

from apps.shopify.services.privacy import apply_retention


class Command(BaseCommand):
    help = (
        "Remove customer data older than CUSTOMER_DATA_RETENTION_DAYS from orders and stored "
        "order webhook payloads, and clear old data-request exports. Safe to run repeatedly."
    )

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=None,
                            help="Override CUSTOMER_DATA_RETENTION_DAYS.")
        parser.add_argument("--dry-run", action="store_true",
                            help="Count what would change without changing it.")

    def handle(self, *args, days, dry_run, **options):
        result = apply_retention(days=days, dry_run=dry_run)
        prefix = "Dry run: would anonymise" if dry_run else "Anonymised"
        self.stdout.write(
            self.style.SUCCESS(
                f"{prefix} {result['orders']} order(s), {result['payloads']} stored "
                f"payload(s), {result['exports']} data-request export(s)."
            )
        )
