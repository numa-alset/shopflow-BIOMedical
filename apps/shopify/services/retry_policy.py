"""When to retry a failed webhook event, and when to give up (V2-13).

- Retryable failures wait ``base × 2^(attempt-1)`` seconds, capped at
  ``SHOPIFY_WEBHOOK_RETRY_MAX_SECONDS``, with "equal jitter" (a random delay
  between half and the full value) so failed events don't all retry at once.
- After ``SHOPIFY_WEBHOOK_MAX_ATTEMPTS`` attempts the event is dead.
- Failures that retrying cannot fix go to dead straight away.
"""

import random
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.shopify.client import ShopifyPermanentError
from apps.shopify.webhooks.errors import NonRetryableWebhookError

# ShopifyPermanentError: Shopify answered 4xx / GraphQL or user errors (V2-24).
NON_RETRYABLE_ERRORS = (
    NonRetryableWebhookError,
    NotImplementedError,
    ValidationError,
    ShopifyPermanentError,
)


def is_retryable(error):
    """False if this error, or any error it was raised from, cannot be fixed by retrying."""
    seen = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, NON_RETRYABLE_ERRORS):
            return False
        seen.add(id(error))
        error = error.__cause__
    return True


def retry_delay(attempt):
    """Seconds to wait after failed attempt number ``attempt`` (1-based)."""
    base = settings.SHOPIFY_WEBHOOK_RETRY_BASE_SECONDS
    cap = settings.SHOPIFY_WEBHOOK_RETRY_MAX_SECONDS
    full = min(base * 2 ** max(attempt - 1, 0), cap)
    return random.uniform(full / 2, full)


def attempts_exhausted(attempts):
    return attempts >= settings.SHOPIFY_WEBHOOK_MAX_ATTEMPTS


def next_attempt_at(attempt, now=None):
    return (now or timezone.now()) + timedelta(seconds=retry_delay(attempt))
