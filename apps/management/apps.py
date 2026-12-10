from django.apps import AppConfig


class ManagementConfig(AppConfig):
    """Management API (V2-19): one place to run and inspect the system. No models."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.management"
    label = "management"
