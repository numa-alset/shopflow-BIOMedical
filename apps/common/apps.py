from django.apps import AppConfig


class CommonConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.common"

    def ready(self):
        # Tracing (V2-21) is off unless OTEL_EXPORTER_OTLP_ENDPOINT is set. Runs before the
        # WSGI handler loads middleware, so the Django instrumentation is in place.
        from apps.common.tracing import setup_tracing

        setup_tracing()
