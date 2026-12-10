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

if CELERY_TASK_ALWAYS_EAGER:
    raise ImproperlyConfigured(
        "CELERY_TASK_ALWAYS_EAGER is for development only: it runs tasks inside web requests."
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
# On by default. Turn off only for a local, HTTP-only run of the production image
# (docker compose); `check --deploy` warns when it is off.
SECURE_SSL_REDIRECT = os.getenv("DJANGO_SECURE_SSL_REDIRECT", "true").lower() not in {
    "0",
    "false",
    "no",
}
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
SECURE_HSTS_SECONDS = int(os.getenv("DJANGO_SECURE_HSTS_SECONDS", "31536000"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
# Preloading is hard to undo (browser lists ship for months), so it is opt-in.
SECURE_HSTS_PRELOAD = os.getenv("DJANGO_SECURE_HSTS_PRELOAD", "").lower() in {"1", "true", "yes"}
if not SECURE_HSTS_PRELOAD:
    # Deliberate choice, not an oversight: keep `check --deploy` clean.
    SILENCED_SYSTEM_CHECKS = ["security.W021"]

# Set DJANGO_BEHIND_PROXY=true when TLS terminates at a load balancer/ingress
# that forwards X-Forwarded-Proto; otherwise SECURE_SSL_REDIRECT would loop.
_behind_proxy = os.getenv("DJANGO_BEHIND_PROXY", "").lower() in {"1", "true", "yes"}
if _behind_proxy:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Behind a proxy every request comes from the proxy's IP, so throttling must read
# the client IP from X-Forwarded-For or all users share one rate-limit bucket.
REST_FRAMEWORK = {
    **REST_FRAMEWORK,
    "NUM_PROXIES": num_proxies_from_env(default=1 if _behind_proxy else 0),
}

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]

# One JSON object per log line in production (V2-17); override with DJANGO_LOG_FORMAT.
LOG_FORMAT = os.getenv("DJANGO_LOG_FORMAT", "json").strip().lower()
LOGGING = build_logging(LOG_FORMAT, LOG_LEVEL)

# Static files: hashed names + compression, served by WhiteNoise (V2-27).
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

# Reuse database connections across requests (seconds; 0 = close after each request).
DATABASES["default"]["CONN_MAX_AGE"] = int(os.getenv("DJANGO_DB_CONN_MAX_AGE", "60"))
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True

# Sentry (V2-28): production environment by default, then initialise.
SENTRY_ENVIRONMENT = os.getenv("SENTRY_ENVIRONMENT", "production").strip()

configure_sentry()

# The API description is for signed-in users only (V2-19). A browser can't send a
# JWT when opening /api/docs/, so the docs also accept the Django admin session:
# sign in at /admin/ first. The API endpoints themselves stay JWT-only.
SPECTACULAR_SETTINGS = {
    **SPECTACULAR_SETTINGS,  # noqa: F405
    "SERVE_PERMISSIONS": ["rest_framework.permissions.IsAuthenticated"],
    "SERVE_AUTHENTICATION": [
        "rest_framework.authentication.SessionAuthentication",
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ],
}
