import os

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F401,F403


DEBUG = False

if not SECRET_KEY:
    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY must be configured in production."
    )

if not SHOPIFY_TOKEN_ENCRYPTION_KEY:
    raise ImproperlyConfigured(
        "SHOPIFY_TOKEN_ENCRYPTION_KEY must be configured in production."
    )

_allowed_hosts = [
    host.strip()
    for host in os.getenv("DJANGO_ALLOWED_HOSTS", "").split(",")
    if host.strip()
]
if not _allowed_hosts or "*" in _allowed_hosts:
    raise ImproperlyConfigured(
        "DJANGO_ALLOWED_HOSTS must contain explicit production hosts."
    )
ALLOWED_HOSTS = _allowed_hosts

_required_database_settings = (
    "POSTGRES_DB",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_HOST",
)
_missing_database_settings = [
    name for name in _required_database_settings if not os.getenv(name, "").strip()
]
if _missing_database_settings:
    raise ImproperlyConfigured(
        "Production PostgreSQL settings must be configured: "
        + ", ".join(_missing_database_settings)
    )

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["POSTGRES_DB"],
        "USER": os.environ["POSTGRES_USER"],
        "PASSWORD": os.environ["POSTGRES_PASSWORD"],
        "HOST": os.environ["POSTGRES_HOST"],
        "PORT": os.getenv("POSTGRES_PORT") or "5432",
    }
}

# HTTPS and browser security
SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
SECURE_HSTS_SECONDS = int(os.getenv("DJANGO_SECURE_HSTS_SECONDS", "31536000"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = False

# Set DJANGO_BEHIND_PROXY=true when TLS terminates at a load balancer/ingress
# that forwards X-Forwarded-Proto; otherwise SECURE_SSL_REDIRECT would loop.
if os.getenv("DJANGO_BEHIND_PROXY", "").lower() in {"1", "true", "yes"}:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]
