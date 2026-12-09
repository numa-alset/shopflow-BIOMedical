import os

from .base import *  # noqa: F401,F403

if not SECRET_KEY:
    SECRET_KEY = "django-insecure-local-development-only"

if not SHOPIFY_TOKEN_ENCRYPTION_KEY:
    SHOPIFY_TOKEN_ENCRYPTION_KEY = "local-development-token-key-only"

# SQLite by default; set POSTGRES_DB to develop or test against PostgreSQL
# (CI does this, since row locking with skip_locked needs PostgreSQL).
if os.getenv("POSTGRES_DB", "").strip():
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.environ["POSTGRES_DB"],
            "USER": os.getenv("POSTGRES_USER", ""),
            "PASSWORD": os.getenv("POSTGRES_PASSWORD", ""),
            "HOST": os.getenv("POSTGRES_HOST", "localhost"),
            "PORT": os.getenv("POSTGRES_PORT") or "5432",
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

DEBUG = os.getenv("DJANGO_DEBUG", "true").lower() in {"1", "true", "yes"}

configure_sentry()
