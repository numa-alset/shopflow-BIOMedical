"""Webhook processing errors (V2-13).

Whether a failure is worth retrying decides between ``retry`` and ``dead``;
see ``apps.shopify.services.retry_policy.is_retryable``.
"""


class ShopifyWebhookProcessingError(Exception):
    """Raised when a Shopify webhook cannot be processed. Retryable by default."""


class NonRetryableWebhookError(ShopifyWebhookProcessingError):
    """Retrying cannot help (bad payload, unsupported topic, inactive shop).

    The event goes straight to ``dead``. Fix the cause, then replay it.
    """
