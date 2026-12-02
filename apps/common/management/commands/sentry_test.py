# python manage.py sentry_test
import sentry_sdk
from django.core.management.base import BaseCommand, CommandError


class SentryTestError(Exception):
    """Deliberate error to check that Sentry receives events."""


class Command(BaseCommand):
    help = "Send a test error to Sentry to check SENTRY_DSN, environment and release."

    def handle(self, *args, **options):
        client = sentry_sdk.get_client()
        # A client without a DSN can still report itself active, so check the DSN.
        if not client.is_active() or not client.options.get("dsn"):
            raise CommandError("Sentry is not configured: set SENTRY_DSN first.")
        try:
            raise SentryTestError("ShopFlow Sentry test event (safe to resolve).")
        except SentryTestError as error:
            event_id = sentry_sdk.capture_exception(error)
        sentry_sdk.flush(timeout=10)
        self.stdout.write(
            self.style.SUCCESS(
                f"Sent test event {event_id} (environment={client.options['environment']}, "
                f"release={client.options['release'] or 'not set'})."
            )
        )
