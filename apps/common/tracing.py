"""OpenTelemetry tracing (V2-21). Off unless an exporter is configured.

Turn it on with the standard variables, e.g.::

    OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318
    OTEL_SERVICE_NAME=shopflow-web        # shopflow-worker for the Celery container

A webhook becomes one trace: the receiver request (Django) → the Celery publish → the
task (trace context travels in the message headers) → ``webhook.process`` → the Shopify
HTTP calls (requests) → ``notification.send``. Spans carry ``shopflow.correlation_id``,
so a sweeper-triggered retry (a new trace) is still found by the same ID in Jaeger/Tempo.

Tracing never stores payloads, tokens, URLs with secrets or customer data in spans.
"""

import logging
import os
from contextlib import contextmanager

from opentelemetry import trace

logger = logging.getLogger(__name__)

_tracer = trace.get_tracer("shopflow")
_configured_pid = None


def tracing_enabled():
    return bool(
        os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
        or os.environ.get("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT")
        or os.environ.get("SHOPFLOW_TRACING_CONSOLE") == "1"
    )


def setup_tracing(exporter=None, *, force=False, instrument=True):
    """Install the tracer provider and auto-instrumentation once per process.

    ``exporter`` (tests) replaces the OTLP exporter. Returns True when tracing is on.
    """
    global _configured_pid
    if _configured_pid == os.getpid() and not force:
        return True
    if exporter is None and not tracing_enabled():
        return False

    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor

    resource = Resource.create(
        {
            "service.name": os.environ.get("OTEL_SERVICE_NAME", "shopflow"),
            "service.version": os.environ.get("GIT_SHA", "dev"),
            "deployment.environment": os.environ.get("SENTRY_ENVIRONMENT", "development"),
        }
    )
    provider = TracerProvider(resource=resource)
    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    elif os.environ.get("SHOPFLOW_TRACING_CONSOLE") == "1":
        from opentelemetry.sdk.trace.export import ConsoleSpanExporter

        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    else:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        # BatchSpanProcessor re-creates its thread after fork (Celery prefork children).
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    if instrument:
        _instrument()
    _configured_pid = os.getpid()
    logger.info("OpenTelemetry tracing enabled")
    return True


def _instrument():
    from opentelemetry.instrumentation.celery import CeleryInstrumentor
    from opentelemetry.instrumentation.django import DjangoInstrumentor
    from opentelemetry.instrumentation.requests import RequestsInstrumentor

    for instrumentor, kwargs in (
        # Health and metrics probes would drown the useful traces.
        (DjangoInstrumentor(), {"excluded_urls": "healthz,readyz,metrics"}),
        (CeleryInstrumentor(), {}),
        (RequestsInstrumentor(), {}),
    ):
        if not instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.instrument(**kwargs)


@contextmanager
def span(name, **attributes):
    """A child span with ``shopflow.*`` attributes. A no-op when tracing is off."""
    clean = {f"shopflow.{key}": value for key, value in attributes.items() if value is not None}
    with _tracer.start_as_current_span(name, attributes=clean) as current:
        yield current


def get_tracer():
    return trace.get_tracer("shopflow")
