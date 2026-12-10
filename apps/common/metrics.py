"""Prometheus metrics (V2-21).

Two kinds:

- **Counters / histograms** are updated where things happen (receiver, worker, Shopify
  client, notification sender), in whatever process that is. With several processes
  (gunicorn workers, Celery prefork children) set ``PROMETHEUS_MULTIPROC_DIR`` so they
  share files; the web container serves ``/metrics``, the worker container serves its own
  on ``CELERY_METRICS_PORT``.
- **State gauges** (webhook events and notifications per status, Celery queue depth) are
  read from PostgreSQL / Redis when Prometheus scrapes, so they are always right and never
  depend on which process counted what.

Label values are bounded (topics, outcomes, channels, queue names): never IDs or domains.
"""

import ipaddress
import logging
import os
import time
from contextlib import contextmanager

from django.conf import settings
from django.http import HttpResponse
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
)
from prometheus_client.core import GaugeMetricFamily

logger = logging.getLogger(__name__)

WEBHOOKS_RECEIVED = Counter(
    "shopflow_webhooks_received_total",
    "Shopify webhooks received by the receiver.",
    ["topic", "result"],  # stored | duplicate | rejected_signature | rejected_shop | invalid
)
WEBHOOKS_PROCESSED = Counter(
    "shopflow_webhooks_processed_total",
    "Webhook event processing attempts by outcome.",
    ["topic", "outcome"],  # succeeded | retry | dead
)
WEBHOOK_PROCESSING_SECONDS = Histogram(
    "shopflow_webhook_processing_seconds",
    "Time to process one webhook event attempt.",
    ["topic"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300),
)
SHOPIFY_REQUESTS = Counter(
    "shopflow_shopify_requests_total",
    "HTTP requests to Shopify by operation and status class.",
    ["operation", "status"],  # 2xx | 4xx | 429 | 5xx | error
)
SHOPIFY_REQUEST_SECONDS = Histogram(
    "shopflow_shopify_request_seconds",
    "Latency of one HTTP request to Shopify.",
    ["operation"],
    buckets=(0.1, 0.25, 0.5, 1, 2, 5, 10, 30),
)
SHOPIFY_THROTTLED = Counter(
    "shopflow_shopify_throttled_total",
    "Shopify throttling: HTTP 429 or GraphQL THROTTLED.",
    ["operation", "kind"],  # http_429 | graphql
)
NOTIFICATIONS_SENT = Counter(
    "shopflow_notifications_total",
    "Notification send attempts by channel and outcome.",
    ["channel", "outcome"],  # sent | retry | failed | skipped
)

CELERY_QUEUES = ("webhooks", "sync", "notifications", "default")
SHOPIFY_OPERATIONS = {"GraphQL request": "graphql", "token request": "token"}


def shopify_operation(what):
    return SHOPIFY_OPERATIONS.get(what, "other")


def status_class(status_code):
    if status_code == 429:
        return "429"
    return f"{status_code // 100}xx"


@contextmanager
def observe_seconds(histogram, **labels):
    started = time.monotonic()
    try:
        yield
    finally:
        histogram.labels(**labels).observe(time.monotonic() - started)


def safe_inc(counter, **labels):
    """Count without ever breaking the caller."""
    try:
        counter.labels(**labels).inc()
    except Exception:  # pragma: no cover - metrics must never break business code
        logger.debug("metric update failed", exc_info=True)


# --------------------------------------------------------------------------- state gauges
class StateCollector:
    """Reads current state from the database and the broker at scrape time."""

    def collect(self):
        yield from self._webhook_events()
        yield from self._notifications()
        yield from self._queue_depth()

    @staticmethod
    def _counts(model, statuses):
        from django.db.models import Count

        counts = dict.fromkeys(statuses, 0)
        rows = model.objects.order_by().values("status").annotate(count=Count("pk"))
        counts.update({row["status"]: row["count"] for row in rows})
        return counts

    def _webhook_events(self):
        from apps.shopify.models import ShopifyWebhookEvent, WebhookEventStatus

        family = GaugeMetricFamily(
            "shopflow_webhook_events", "Stored webhook events by status.", labels=["status"]
        )
        try:
            counts = self._counts(ShopifyWebhookEvent, WebhookEventStatus.values)
        except Exception:
            logger.warning("Metrics: could not count webhook events", exc_info=True)
            return
        for status, count in counts.items():
            family.add_metric([status], count)
        yield family

    def _notifications(self):
        from apps.notifications.models import Notification

        family = GaugeMetricFamily(
            "shopflow_notifications", "Stored notifications by status.", labels=["status"]
        )
        try:
            counts = self._counts(Notification, Notification.Status.values)
        except Exception:
            logger.warning("Metrics: could not count notifications", exc_info=True)
            return
        for status, count in counts.items():
            family.add_metric([status], count)
        yield family

    def _queue_depth(self):
        family = GaugeMetricFamily(
            "shopflow_celery_queue_depth",
            "Messages waiting in each Celery queue (Redis list length).",
            labels=["queue"],
        )
        broker = getattr(settings, "CELERY_BROKER_URL", "") or ""
        if not broker.startswith(("redis://", "rediss://")) or settings.CELERY_TASK_ALWAYS_EAGER:
            return
        try:
            import redis

            client = redis.Redis.from_url(broker, socket_connect_timeout=1, socket_timeout=1)
            for queue in CELERY_QUEUES:
                family.add_metric([queue], client.llen(queue))
        except Exception:
            logger.warning("Metrics: could not read Celery queue depth")
            return
        yield family


# --------------------------------------------------------------------------- exposition
class _DefaultRegistryCollector:
    """Single-process mode: everything in the default registry (our metrics, process
    and platform collectors)."""

    def collect(self):
        from prometheus_client import REGISTRY

        yield from REGISTRY.collect()


def build_registry():
    """Registry for one scrape: process metrics (multi-process aware) + state gauges."""
    registry = CollectorRegistry()
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        from prometheus_client import multiprocess

        multiprocess.MultiProcessCollector(registry)
    else:
        registry.register(_DefaultRegistryCollector())
    if getattr(settings, "METRICS_INCLUDE_STATE", True):
        registry.register(StateCollector())
    return registry


def _client_ip(request):
    return request.META.get("REMOTE_ADDR", "")


def metrics_allowed(request):
    """Bearer ``METRICS_TOKEN`` when set; otherwise only private / loopback clients."""
    token = settings.METRICS_TOKEN
    if token:
        import hmac

        header = request.headers.get("Authorization", "")
        return hmac.compare_digest(header, f"Bearer {token}")
    if request.headers.get("X-Forwarded-For"):
        # Came through a proxy, so REMOTE_ADDR is the proxy, not the client: never trust it.
        return False
    try:
        address = ipaddress.ip_address(_client_ip(request))
    except ValueError:
        return False
    return address.is_private or address.is_loopback


class MetricsMiddleware:
    """Serves ``/metrics`` before host validation and the HTTPS redirect, so an internal
    Prometheus can scrape the container by IP over plain HTTP. Not logged."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path_info.rstrip("/") != "/metrics" or not settings.METRICS_ENABLED:
            return self.get_response(request)
        if request.method not in ("GET", "HEAD"):
            return HttpResponse(status=405)
        if not metrics_allowed(request):
            return HttpResponse(status=403)
        return HttpResponse(generate_latest(build_registry()), content_type=CONTENT_TYPE_LATEST)


def start_worker_metrics_server(port):
    """Celery worker: serve this container's metrics on ``port`` (state gauges excluded,
    the web container already reports them)."""
    from prometheus_client import start_http_server

    registry = CollectorRegistry()
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        from prometheus_client import multiprocess

        multiprocess.MultiProcessCollector(registry)
    else:
        from prometheus_client import REGISTRY

        registry = REGISTRY
    start_http_server(port, registry=registry)
    logger.info("Celery worker metrics on port %s", port)


def clear_multiprocess_dir():
    """Remove stale metric files at process-group start (gunicorn master, Celery main)."""
    path = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
    if not path:
        return
    os.makedirs(path, exist_ok=True)
    for name in os.listdir(path):
        if name.endswith(".db"):
            try:
                os.remove(os.path.join(path, name))
            except OSError:
                pass


def mark_process_dead(pid):
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        from prometheus_client import multiprocess

        multiprocess.mark_process_dead(pid)
