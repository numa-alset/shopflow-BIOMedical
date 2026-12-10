"""Sentry error tracking (V2-28). Off unless SENTRY_DSN is set.

Privacy first: no user identity, cookies, request bodies (webhook bodies
contain customer data), query strings, stack frame variables or SQL
parameters are sent. ``scrub_event`` runs ``redact`` over everything else.
Log records do not create Sentry events (they stay breadcrumbs): the worker
reports a webhook event explicitly when it goes dead, so retries don't spam.
"""

import logging

import sentry_sdk
from sentry_sdk.integrations.celery import CeleryIntegration
from sentry_sdk.integrations.django import DjangoIntegration
from sentry_sdk.integrations.logging import LoggingIntegration

from apps.common.redaction import redact

# Request headers worth seeing in an issue; everything else (HMAC, tokens) is dropped.
SAFE_REQUEST_HEADERS = [
    "user-agent",
    "content-type",
    "content-length",
    "x-request-id",
    "x-shopify-topic",
    "x-shopify-shop-domain",
    "x-shopify-webhook-id",
    "x-shopify-api-version",
]

DATA_COLLECTION = {
    "user_info": False,
    "cookies": {"mode": "off"},
    "http_headers": {"request": {"mode": "allowlist", "terms": SAFE_REQUEST_HEADERS}},
    "http_bodies": [],
    "url_query_params": {"mode": "off"},
    "stack_frame_variables": False,
    "database_query_data": False,
}


def _scrub(value):
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        return {key: _scrub(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_scrub(item) for item in value)
    return value


def scrub_event(event, hint):
    """before_send: remove secrets and customer emails from every string in the event."""
    return _scrub(event)


def init_sentry(*, dsn, environment, release=None, traces_sample_rate=0.0, transport=None):
    """Initialise Sentry. Returns False (and does nothing) when ``dsn`` is empty."""
    if not dsn:
        return False
    sentry_sdk.init(
        dsn=dsn,
        environment=environment,
        release=release or None,
        traces_sample_rate=traces_sample_rate,
        data_collection=DATA_COLLECTION,
        max_request_body_size="never",
        before_send=scrub_event,
        integrations=[
            DjangoIntegration(),
            # Exceptions that escape a Celery task, tagged with the task name (V2-14).
            CeleryIntegration(),
            LoggingIntegration(level=logging.INFO, event_level=None),
        ],
        transport=transport,
    )
    return True
