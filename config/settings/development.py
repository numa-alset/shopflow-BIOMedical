import os

from .base import *  # noqa: F401,F403


if not SECRET_KEY:
    SECRET_KEY = "django-insecure-local-development-only"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / "db.sqlite3",
    }
}

DEBUG = os.getenv("DJANGO_DEBUG", "true").lower() in {"1", "true", "yes"}
