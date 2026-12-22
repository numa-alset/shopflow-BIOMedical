import os
from datetime import timedelta
from pathlib import Path

from celery.schedules import crontab
from django.core.exceptions import ImproperlyConfigured
from kombu import Queue

BASE_DIR = Path(__file__).resolve().parent.parent.parent


def num_proxies_from_env(default):
    """Read DJANGO_NUM_PROXIES; fall back to ``default`` when unset."""
    raw = os.getenv("DJANGO_NUM_PROXIES", "").strip()
    if not raw:
        return default
    if not raw.isdecimal():
        raise ImproperlyConfigured("DJANGO_NUM_PROXIES must be a whole number (0 or more).")
    return int(raw)


try:  # Load a local .env file when python-dotenv is installed.
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional convenience dependency
    load_dotenv = None
if load_dotenv is not None:
    load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "").strip()
ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
    if host.strip()
]

# Applications
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework_simplejwt",
    "drf_spectacular",
    "apps.common",
    "apps.accounts",
    "apps.products",
    "apps.orders",
    "apps.shopify",
    "apps.notifications",
    "apps.inventory",
    "apps.management",
    "apps.audit",
    "apps.shops",
]

# Request handling
MIDDLEWARE = [
    # /healthz and /readyz: answered before host checks and the HTTPS redirect (V2-27).
    "apps.common.health.HealthCheckMiddleware",
    "apps.common.metrics.MetricsMiddleware",
    # So every later middleware and view logs with the request ID.
    "apps.common.middleware.RequestIdMiddleware",
    # Client IP and request ID for audit entries (V2-20).
    "apps.audit.context.AuditContextMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # Serves collected static files (admin) from the app server (V2-27).
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# Authentication
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ),
    "DEFAULT_PERMISSION_CLASSES": (
        "rest_framework.permissions.IsAuthenticated",
    ),
    "DEFAULT_PAGINATION_CLASS": "config.pagination.DefaultPagination",
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "PAGE_SIZE": 50,
    "DEFAULT_FILTER_BACKENDS": [
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ],
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": os.getenv("DJANGO_THROTTLE_ANON", "100/hour"),
        "user": os.getenv("DJANGO_THROTTLE_USER", "1000/hour"),
        "login": os.getenv("DJANGO_THROTTLE_LOGIN", "10/min"),
        "token_refresh": os.getenv("DJANGO_THROTTLE_TOKEN_REFRESH", "30/min"),
    },
    # How many of our own reverse proxies sit in front of Django. 0 = use
    # REMOTE_ADDR and ignore X-Forwarded-For (which clients can forge).
    # Production defaults to 1 when DJANGO_BEHIND_PROXY is set.
    "NUM_PROXIES": num_proxies_from_env(default=0),
}
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=60),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
}

# Shopify integration
SHOPIFY_CLIENT_ID = os.getenv("SHOPIFY_CLIENT_ID", "")
SHOPIFY_CLIENT_SECRET = os.getenv("SHOPIFY_CLIENT_SECRET", "")
SHOPIFY_API_VERSION = os.getenv("SHOPIFY_API_VERSION", "2026-10")
SHOPIFY_WEBHOOK_BASE_URL = os.getenv("SHOPIFY_WEBHOOK_BASE_URL", "")
# Shopify API client (V2-24): timeouts and in-call retries for 429 / 5xx / timeouts.
# A longer wait than MAX_RETRY_WAIT is left to the webhook event's retry policy below.
SHOPIFY_HTTP_CONNECT_TIMEOUT_SECONDS = float(os.getenv("SHOPIFY_HTTP_CONNECT_TIMEOUT_SECONDS", "5"))
SHOPIFY_HTTP_READ_TIMEOUT_SECONDS = float(os.getenv("SHOPIFY_HTTP_READ_TIMEOUT_SECONDS", "30"))
SHOPIFY_HTTP_MAX_RETRIES = int(os.getenv("SHOPIFY_HTTP_MAX_RETRIES", "3"))
SHOPIFY_HTTP_MAX_RETRY_WAIT_SECONDS = float(os.getenv("SHOPIFY_HTTP_MAX_RETRY_WAIT_SECONDS", "10"))

# Webhook retry policy (V2-13): exponential backoff with jitter, then dead.
# Delay after attempt n is base × 2^(n-1) seconds (capped), randomised between half and full.
SHOPIFY_WEBHOOK_MAX_ATTEMPTS = int(os.getenv("SHOPIFY_WEBHOOK_MAX_ATTEMPTS", "5"))
SHOPIFY_WEBHOOK_RETRY_BASE_SECONDS = int(os.getenv("SHOPIFY_WEBHOOK_RETRY_BASE_SECONDS", "30"))
SHOPIFY_WEBHOOK_RETRY_MAX_SECONDS = int(os.getenv("SHOPIFY_WEBHOOK_RETRY_MAX_SECONDS", "3600"))
# An event still "processing" after this long is treated as abandoned (worker crashed)
# and claimed again. Keep it well above the slowest handler.
SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS = int(
    os.getenv("SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS", "600")
)
# Inventory reconciliation (V2-23). A run needs attention (notification, V2-18)
# when it fixes at least this many variants, or when this many runs in a row failed.
RECONCILIATION_ALERT_FIX_THRESHOLD = int(os.getenv("RECONCILIATION_ALERT_FIX_THRESHOLD", "25"))
RECONCILIATION_ALERT_FAILURE_STREAK = int(os.getenv("RECONCILIATION_ALERT_FAILURE_STREAK", "3"))
# A "running" run younger than this blocks a manual "run now" (V2-19).
RECONCILIATION_RUN_LOCK_SECONDS = int(os.getenv("RECONCILIATION_RUN_LOCK_SECONDS", "1800"))

# Background tasks (V2-14): Celery with Redis as the broker.
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", "redis://localhost:6379/0")
# No result backend: outcomes are already stored in the database
# (webhook event status, ReconciliationRun).
CELERY_TASK_IGNORE_RESULT = True
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_ACCEPT_CONTENT = ["json"]
# Acknowledge only after the task finishes, so a crashed worker's task is delivered again.
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
# Keep the hard limit below SHOPIFY_WEBHOOK_PROCESSING_TIMEOUT_SECONDS: a killed task's
# event must still look "processing" until its lease expires, then be claimed again.
CELERY_TASK_SOFT_TIME_LIMIT = int(os.getenv("CELERY_TASK_SOFT_TIME_LIMIT", "240"))
CELERY_TASK_TIME_LIMIT = int(os.getenv("CELERY_TASK_TIME_LIMIT", "300"))
# Must exceed the longest retry delay (SHOPIFY_WEBHOOK_RETRY_MAX_SECONDS). Otherwise,
# with acks_late, Redis hands a delayed task out again and it runs twice.
CELERY_BROKER_TRANSPORT_OPTIONS = {
    "visibility_timeout": int(os.getenv("CELERY_BROKER_VISIBILITY_TIMEOUT", "7200")),
    # The webhook receiver publishes inside the request (V2-15). With Redis down, kombu
    # would retry the connection for ~6 s, close to Shopify's 5 s delivery timeout. Fail at
    # once instead: the row is saved and the sweeper re-sends. Workers are unaffected: they
    # reconnect with broker_connection_max_retries.
    "max_retries": 0,
    "socket_connect_timeout": 2,
}
# Leave the root logger alone so the structured logging below (V2-17) stays in place.
CELERY_WORKER_HIJACK_ROOT_LOGGER = False
CELERY_TIMEZONE = "UTC"
# Queues: webhook processing never waits behind a long reconciliation or sync.
# Run a worker per queue (or group) with -Q, e.g. `celery -A config worker -Q webhooks`.
CELERY_TASK_QUEUES = (
    Queue("webhooks"),
    Queue("sync"),
    Queue("notifications"),
    Queue("default"),
)
CELERY_TASK_DEFAULT_QUEUE = "default"
# Routes match the task's explicit name= (never its module path), so moving code does not
# break routing or the Beat schedule. First match wins; anything unmatched goes to "default".
CELERY_TASK_ROUTES = {
    "shopify.process_webhook_event": {"queue": "webhooks"},
    "shopify.reconcile_*": {"queue": "sync"},
    "shopify.sync_*": {"queue": "sync"},
    "notifications.*": {"queue": "notifications"},
}
# Periodic jobs, kept in code (not django-celery-beat): two jobs that rarely change, reviewed
# in git, no extra tables. Run exactly ONE beat process, or every job runs twice.
CELERY_BEAT_SCHEDULE = {
    # Full catalog sync (V2-37): products whose webhooks were missed, before reconciliation.
    "catalog-sync-nightly": {
        "task": "shopify.sync_catalog_all",
        "schedule": crontab(hour=1, minute=45),
    },
    # Full order sync (V2-22): orders whose webhooks were missed. After the catalog, so
    # line items find their variants; before the retention job, which anonymises old ones.
    "order-sync-nightly": {
        "task": "shopify.sync_orders_all",
        "schedule": crontab(hour=2, minute=10),
    },
    "inventory-reconciliation-nightly": {
        "task": "shopify.reconcile_inventory_all",
        "schedule": crontab(hour=2, minute=30),
    },
    "webhook-subscriptions-daily": {
        "task": "shopify.sync_webhook_subscriptions_all",
        "schedule": crontab(hour=3, minute=15),
    },
    # GDPR retention (V2-29): anonymise customer data older than the retention period.
    "customer-data-retention-daily": {
        "task": "shopify.apply_customer_data_retention",
        "schedule": crontab(hour=4, minute=0),
    },
    # Notifications (V2-18): collect alert/reconciliation outboxes, re-send lost messages.
    "notifications-dispatch": {
        "task": "notifications.dispatch_due",
        "schedule": 60.0,
    },
    # The database row is the outbox (V2-15): re-send what lost its message.
    "webhook-sweeper": {
        "task": "shopify.requeue_due_events",
        "schedule": 60.0,
    },
}
# Development only: run tasks in-process without Redis (tests turn this on themselves).
CELERY_TASK_ALWAYS_EAGER = os.getenv("CELERY_TASK_ALWAYS_EAGER", "false").lower() in {
    "1",
    "true",
    "yes",
}
# Dedicated key for encrypting stored shop access tokens. It intentionally
# does NOT fall back to DJANGO_SECRET_KEY: rotating the Django secret must not
# make stored Shopify tokens undecryptable.
SHOPIFY_TOKEN_ENCRYPTION_KEY = os.getenv("SHOPIFY_TOKEN_ENCRYPTION_KEY", "").strip()

# Shared console logging for Django and application modules.
# Structured logging (V2-17). DJANGO_LOG_FORMAT: "console" (readable) or "json"
# (one JSON object per line, for log collectors). Production defaults to json.
LOG_FORMAT = os.getenv("DJANGO_LOG_FORMAT", "console").strip().lower()
LOG_LEVEL = os.getenv("DJANGO_LOG_LEVEL", "INFO").strip().upper()


def build_logging(log_format, level):
    formatter = "json" if log_format == "json" else "console"
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {
            "context": {"()": "apps.common.logging.ContextFilter"},
        },
        "formatters": {
            "console": {"()": "apps.common.logging.ConsoleFormatter"},
            "json": {"()": "apps.common.logging.JsonFormatter"},
        },
        "handlers": {
            "console": {
                "class": "logging.StreamHandler",
                "formatter": formatter,
                "filters": ["context"],
            },
        },
        "root": {"handlers": ["console"], "level": level},
        "loggers": {
            # Drop Django's default handlers (console in DEBUG, mail_admins) so its
            # messages go through our formatter once, via the root handler.
            "django": {"handlers": [], "level": level, "propagate": True},
            # RequestIdMiddleware already logs one line per request.
            "django.server": {"level": "WARNING"},
        },
    }


LOGGING = build_logging(LOG_FORMAT, LOG_LEVEL)


# Customer data retention (V2-29). Orders keep their business data, but customer data on
# orders and in stored order webhook payloads is removed after this many days.
CUSTOMER_DATA_RETENTION_DAYS = int(os.getenv("CUSTOMER_DATA_RETENTION_DAYS", "365"))
# Data request exports (personal data for the merchant to send on) are cleared after this.
PRIVACY_EXPORT_RETENTION_DAYS = int(os.getenv("PRIVACY_EXPORT_RETENTION_DAYS", "30"))


# Error tracking (V2-28). Off unless SENTRY_DSN is set.
SENTRY_DSN = os.getenv("SENTRY_DSN", "").strip()
SENTRY_ENVIRONMENT = os.getenv("SENTRY_ENVIRONMENT", "development").strip()
# Set SENTRY_RELEASE (or GIT_SHA, e.g. from the Docker build) to tie errors to a deploy.
SENTRY_RELEASE = (os.getenv("SENTRY_RELEASE") or os.getenv("GIT_SHA") or "").strip()
SENTRY_TRACES_SAMPLE_RATE = float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0") or 0)


def configure_sentry():
    from apps.common.sentry import init_sentry

    init_sentry(
        dsn=SENTRY_DSN,
        environment=SENTRY_ENVIRONMENT,
        release=SENTRY_RELEASE,
        traces_sample_rate=SENTRY_TRACES_SAMPLE_RATE,
    )

# Notifications (V2-18). Slack: incoming webhook URL, or a bot token + channel (the token
# wins). Both are secrets: environment only, never logged.
SLACK_WEBHOOK_URL = os.getenv("SLACK_WEBHOOK_URL", "")
SLACK_BOT_TOKEN = os.getenv("SLACK_BOT_TOKEN", "")
SLACK_CHANNEL = os.getenv("SLACK_CHANNEL", "")
# E-mail goes to the shop's owners and admins when the severity is at least this
# (per-shop overrides: NotificationRoute).
NOTIFICATION_EMAIL_MIN_SEVERITY = os.getenv("NOTIFICATION_EMAIL_MIN_SEVERITY", "warning")
if NOTIFICATION_EMAIL_MIN_SEVERITY not in {"info", "warning", "critical"}:
    raise ImproperlyConfigured("NOTIFICATION_EMAIL_MIN_SEVERITY must be info, warning or critical.")
if SLACK_WEBHOOK_URL and not SLACK_WEBHOOK_URL.startswith("https://"):
    raise ImproperlyConfigured("SLACK_WEBHOOK_URL must be an https:// URL.")
NOTIFICATION_MAX_ATTEMPTS = int(os.getenv("NOTIFICATION_MAX_ATTEMPTS", "5"))
NOTIFICATION_RETRY_BASE_SECONDS = int(os.getenv("NOTIFICATION_RETRY_BASE_SECONDS", "60"))
# Must stay below CELERY_BROKER_VISIBILITY_TIMEOUT (a test checks it).
NOTIFICATION_RETRY_MAX_SECONDS = int(os.getenv("NOTIFICATION_RETRY_MAX_SECONDS", "3600"))
# A claimed notification whose worker died is picked up again after this.
NOTIFICATION_SEND_LEASE_SECONDS = int(os.getenv("NOTIFICATION_SEND_LEASE_SECONDS", "300"))
NOTIFICATION_HTTP_CONNECT_TIMEOUT_SECONDS = float(
    os.getenv("NOTIFICATION_HTTP_CONNECT_TIMEOUT_SECONDS", "5")
)
NOTIFICATION_HTTP_READ_TIMEOUT_SECONDS = float(
    os.getenv("NOTIFICATION_HTTP_READ_TIMEOUT_SECONDS", "10")
)

# E-mail (V2-18). Development prints mails to the console; production uses SMTP.
EMAIL_BACKEND = os.getenv("DJANGO_EMAIL_BACKEND", "django.core.mail.backends.smtp.EmailBackend")
EMAIL_HOST = os.getenv("EMAIL_HOST", "localhost")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "true").lower() in {"1", "true", "yes"}
EMAIL_USE_SSL = os.getenv("EMAIL_USE_SSL", "false").lower() in {"1", "true", "yes"}
EMAIL_TIMEOUT = int(os.getenv("EMAIL_TIMEOUT", "10"))
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "ShopFlow <shopflow@localhost>")
SERVER_EMAIL = DEFAULT_FROM_EMAIL

# OpenAPI schema (V2-19), served at /api/schema/ (Swagger UI at /api/docs/).
SPECTACULAR_SETTINGS = {
    "TITLE": "ShopFlow BIOMedical API",
    "DESCRIPTION": (
        "Internal ERP API. Authenticate with a JWT from /api/auth/login/ "
        "(Authorization: Bearer <access>). Pass ?shop_id=<id> when you belong to several shops."
    ),
    "VERSION": "2.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
    "SCHEMA_PATH_PREFIX": r"/api/",
    "COMPONENT_SPLIT_REQUEST": True,
    "ENUM_NAME_OVERRIDES": {
        "SeverityEnum": "apps.notifications.events.Severity",
        "WebhookEventStatusEnum": "apps.shopify.models.WebhookEventStatus",
        "NotificationStatusEnum": "apps.notifications.models.Notification.Status",
        "AlertStatusEnum": "apps.inventory.models.InventoryAlert.Status",
        "ReconciliationStatusEnum": "apps.inventory.models.ReconciliationRun.Status",
    },
    # Production narrows this to authenticated users.
    "SERVE_PERMISSIONS": ["rest_framework.permissions.AllowAny"],
}

# Metrics (V2-21). /metrics is served by the web container; with METRICS_TOKEN set it
# needs "Authorization: Bearer <token>", otherwise only private/loopback clients get it.
METRICS_ENABLED = os.getenv("METRICS_ENABLED", "true").lower() in {"1", "true", "yes"}
METRICS_TOKEN = os.getenv("METRICS_TOKEN", "")
# Webhook-event / notification counts and Celery queue depth, read at scrape time.
METRICS_INCLUDE_STATE = os.getenv("METRICS_INCLUDE_STATE", "true").lower() in {"1", "true", "yes"}
# The Celery worker serves its own metrics on this port (0 = off).
CELERY_METRICS_PORT = int(os.getenv("CELERY_METRICS_PORT", "0"))
