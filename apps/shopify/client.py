"""Shopify Admin API client.

Resilience (V2-24):

- One HTTP path (``_post``) with bounded retries for timeouts, connection
  errors, 429 and 5xx. ``Retry-After`` is respected. A wait longer than
  ``SHOPIFY_HTTP_MAX_RETRY_WAIT_SECONDS`` is not slept through: the call
  raises ``ShopifyRetryableError`` and the webhook event's own backoff takes
  over (V2-13).
- Other 4xx answers raise ``ShopifyPermanentError`` at once. A 401 first
  refreshes the access token once.
- GraphQL cost throttling: ``THROTTLED`` errors (sent with HTTP 200) wait
  for the cost budget to refill, and the client waits *before* a query when
  the last reported budget is lower than the last query's cost.
- Token refresh locks the shop row, so concurrent workers refresh once and
  reuse each other's token.
- Error messages never include tokens, secrets or response bodies.
"""

import logging
import random
import re
import time
from datetime import timedelta

import requests
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import transaction
from django.utils import timezone

from apps.common import metrics, tracing
from apps.shops.domain import normalize_shop_domain
from apps.shops.models import Shop

logger = logging.getLogger(__name__)

TOKEN_REUSE_MARGIN = timedelta(seconds=60)


class ShopifyAPIError(Exception):
    """Raised when communication with Shopify fails."""

    def __init__(self, message, *, status_code=None):
        super().__init__(message)
        self.status_code = status_code  # HTTP status, when Shopify answered with one


class ShopifyRetryableError(ShopifyAPIError):
    """Temporary failure (timeout, 429, 5xx, throttled). Trying again later can succeed."""


class ShopifyPermanentError(ShopifyAPIError):
    """Shopify rejected the request (4xx, GraphQL/user errors). Retrying won't help."""


def raise_for_user_errors(payload, operation):
    """Raise ShopifyPermanentError if a mutation payload contains userErrors."""
    errors = (payload or {}).get("userErrors") or []
    if errors:
        messages = "; ".join(str(error.get("message", error)) for error in errors)
        raise ShopifyPermanentError(f"Shopify {operation} failed: {messages}")


def _retry_after_seconds(response):
    value = response.headers.get("Retry-After")
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return None
    return max(seconds, 0.0)


class ShopifyClient:

    def __init__(self, shop):
        if not isinstance(shop, Shop):
            raise ImproperlyConfigured(
                "An active Shop instance is required for Shopify operations."
            )
        if not shop.is_active:
            raise ImproperlyConfigured(
                f"Shop {shop.domain} is inactive."
            )

        self.shop_record = shop
        self.shop = self._get_shop_domain(shop.domain)
        self.client_id = settings.SHOPIFY_CLIENT_ID
        self.client_secret = settings.SHOPIFY_CLIENT_SECRET
        self.api_version = settings.SHOPIFY_API_VERSION

        if not all((self.client_id, self.client_secret)):
            raise ImproperlyConfigured(
                "Shopify credentials are missing."
            )

        if not re.fullmatch(r"\d{4}-\d{2}", self.api_version):
            raise ImproperlyConfigured(
                "SHOPIFY_API_VERSION must use YYYY-MM format."
            )

        self.base_url = (
            f"https://{self.shop}/admin/api/{self.api_version}"
        )

        self.timeout = (
            settings.SHOPIFY_HTTP_CONNECT_TIMEOUT_SECONDS,
            settings.SHOPIFY_HTTP_READ_TIMEOUT_SECONDS,
        )
        self.max_retries = settings.SHOPIFY_HTTP_MAX_RETRIES
        self.max_retry_wait = settings.SHOPIFY_HTTP_MAX_RETRY_WAIT_SECONDS

        # Last GraphQL cost budget reported by Shopify (see _record_throttle).
        self._budget = None

    @staticmethod
    def _get_shop_domain(shop):
        try:
            return normalize_shop_domain(shop)
        except ValidationError as error:
            raise ImproperlyConfigured(
                "Shop domain must be a valid Shopify store domain."
            ) from error

    # --------------------------------------------------
    # HTTP
    # --------------------------------------------------

    def _backoff(self, attempt):
        return min(random.uniform(0.5, 1.0) * 2**attempt, self.max_retry_wait)

    def _post(self, url, *, what, headers=None, **kwargs):
        """POST with bounded retries for transient failures. Returns the response.

        ``what`` names the call in error messages; never put secrets in it.
        """
        for attempt in range(self.max_retries + 1):
            retries_left = attempt < self.max_retries
            try:
                response = self._send(url, what, headers=headers, **kwargs)
            except (requests.Timeout, requests.ConnectionError) as error:
                if retries_left:
                    time.sleep(self._backoff(attempt))
                    continue
                raise ShopifyRetryableError(
                    f"Shopify {what} failed: {type(error).__name__} after "
                    f"{attempt + 1} attempts."
                ) from error
            except requests.RequestException as error:
                raise ShopifyAPIError(f"Shopify {what} failed: {type(error).__name__}.") from error

            status = response.status_code
            if status == 429 or status >= 500:
                wait = _retry_after_seconds(response)
                if wait is None:
                    wait = self._backoff(attempt)
                if retries_left and wait <= self.max_retry_wait:
                    logger.warning(
                        "Shopify %s returned HTTP %s, retrying in %.1fs", what, status, wait
                    )
                    time.sleep(wait)
                    continue
                raise ShopifyRetryableError(
                    f"Shopify {what} failed: HTTP {status} after {attempt + 1} attempts.",
                    status_code=status,
                )
            if 400 <= status < 500:
                # Body left out on purpose: it can echo request data.
                raise ShopifyPermanentError(
                    f"Shopify {what} failed: HTTP {status}.", status_code=status
                )
            return response

        raise AssertionError("unreachable")  # pragma: no cover

    def _send(self, url, what, *, headers=None, **kwargs):
        """One HTTP POST, timed and counted (V2-21). Exceptions pass through."""
        operation = metrics.shopify_operation(what)
        started = time.monotonic()
        try:
            response = requests.post(url, headers=headers, timeout=self.timeout, **kwargs)
        except requests.RequestException:
            metrics.safe_inc(metrics.SHOPIFY_REQUESTS, operation=operation, status="error")
            raise
        finally:
            metrics.SHOPIFY_REQUEST_SECONDS.labels(operation=operation).observe(
                time.monotonic() - started
            )
        status = metrics.status_class(response.status_code)
        metrics.safe_inc(metrics.SHOPIFY_REQUESTS, operation=operation, status=status)
        if response.status_code == 429:
            metrics.safe_inc(metrics.SHOPIFY_THROTTLED, operation=operation, kind="http_429")
        return response

    @staticmethod
    def _json(response, what):
        try:
            return response.json()
        except ValueError as error:
            raise ShopifyAPIError(f"Shopify {what} returned invalid JSON.") from error

    # --------------------------------------------------
    # ACCESS TOKEN
    # --------------------------------------------------

    @staticmethod
    def _usable_token(shop, now):
        if (
            shop.shopify_access_token
            and shop.shopify_token_expires_at
            and shop.shopify_token_expires_at > now + TOKEN_REUSE_MARGIN
        ):
            return shop.shopify_access_token
        return None

    def get_access_token(self, *, rejected_token=None):
        """Return a valid access token, fetching a new one if needed.

        ``rejected_token``: a token Shopify just answered 401 for. It is not
        reused even if it has not expired yet.
        """
        token = self._usable_token(self.shop_record, timezone.now())
        if token and token != rejected_token:
            return token

        with transaction.atomic():
            # Lock the row: concurrent workers wait here, and the second one
            # finds the token the first one stored instead of fetching another.
            shop = Shop.objects.select_for_update().get(pk=self.shop_record.pk)
            token = self._usable_token(shop, timezone.now())
            if not token or token == rejected_token:
                token, expires_at = self._request_token()
                shop.shopify_access_token = token
                shop.shopify_token_expires_at = expires_at
                shop.save(
                    update_fields=[
                        "shopify_access_token",
                        "shopify_token_expires_at",
                        "updated_at",
                    ]
                )

        self.shop_record.shopify_access_token = shop.shopify_access_token
        self.shop_record.shopify_token_expires_at = shop.shopify_token_expires_at
        return token

    def _request_token(self):
        response = self._post(
            f"https://{self.shop}/admin/oauth/access_token",
            what="token request",
            data={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
            },
        )
        data = self._json(response, "token request")

        if not isinstance(data, dict):
            raise ShopifyAPIError(
                "Invalid Shopify token response."
            )

        token = data.get("access_token")

        if not isinstance(token, str) or not token:
            raise ShopifyAPIError(
                "Shopify did not return an access token."
            )

        expires_in = data.get("expires_in")
        if (
            isinstance(expires_in, bool)
            or not isinstance(expires_in, int)
            or expires_in <= 0
        ):
            raise ShopifyAPIError(
                "Shopify returned an invalid token expiration."
            )

        return token, timezone.now() + timedelta(seconds=expires_in)

    # --------------------------------------------------
    # GRAPHQL COST THROTTLING
    # --------------------------------------------------

    def _record_throttle(self, result):
        cost = ((result.get("extensions") or {}).get("cost")) or {}
        status = cost.get("throttleStatus") or {}
        try:
            self._budget = {
                "available": float(status["currentlyAvailable"]),
                "maximum": float(status["maximumAvailable"]),
                "restore_rate": float(status["restoreRate"]),
                "last_cost": float(
                    cost.get("requestedQueryCost") or cost.get("actualQueryCost") or 0
                ),
                "at": time.monotonic(),
            }
        except (KeyError, TypeError, ValueError):
            pass  # Shopify didn't report cost; keep the previous estimate.

    def _seconds_until_budget(self, needed):
        """How long until `needed` cost points are available, from the last report."""
        budget = self._budget
        if not budget or budget["restore_rate"] <= 0:
            return 0.0
        elapsed = max(time.monotonic() - budget["at"], 0.0)
        available = min(
            budget["maximum"], budget["available"] + elapsed * budget["restore_rate"]
        )
        return max((needed - available) / budget["restore_rate"], 0.0)

    # --------------------------------------------------
    # GRAPHQL CLIENT
    # --------------------------------------------------

    def graphql(self, query, variables=None):
        """Run one GraphQL operation (retries, throttling and token refresh included)."""
        with tracing.span("shopify.graphql", shop_id=self.shop_record.pk):
            return self._graphql(query, variables)

    def _graphql(self, query, variables=None):
        url = f"{self.base_url}/graphql.json"
        rejected_token = None

        # Proactive: the last query left too little budget for another one like it.
        if self._budget:
            wait = self._seconds_until_budget(self._budget["last_cost"])
            if wait > 0:
                time.sleep(min(wait, self.max_retry_wait))

        for attempt in range(self.max_retries + 1):
            token = self.get_access_token(rejected_token=rejected_token)
            try:
                response = self._post(
                    url,
                    what="GraphQL request",
                    json={"query": query, "variables": variables or {}},
                    headers={
                        "Content-Type": "application/json",
                        "X-Shopify-Access-Token": token,
                    },
                )
            except ShopifyPermanentError as error:
                if error.status_code == 401 and rejected_token is None:
                    # Token revoked or expired early: fetch a new one, try once more.
                    rejected_token = token
                    continue
                raise

            result = self._json(response, "GraphQL request")

            if not isinstance(result, dict):
                raise ShopifyAPIError(
                    "Invalid Shopify GraphQL response."
                )

            self._record_throttle(result)

            errors = result.get("errors")
            if errors:
                codes = {
                    (error.get("extensions") or {}).get("code")
                    for error in errors
                    if isinstance(error, dict)
                }
                if codes == {"THROTTLED"}:
                    metrics.safe_inc(metrics.SHOPIFY_THROTTLED, operation="graphql", kind="graphql")
                    needed = (self._budget or {}).get("last_cost") or 0
                    wait = self._seconds_until_budget(needed) or self._backoff(attempt)
                    if attempt < self.max_retries and wait <= self.max_retry_wait:
                        time.sleep(wait)
                        continue
                    raise ShopifyRetryableError("Shopify GraphQL request throttled.")

                messages = "; ".join(
                    str(error.get("message", error)) if isinstance(error, dict) else str(error)
                    for error in errors
                )
                raise ShopifyPermanentError(f"Shopify GraphQL errors: {messages}")

            data = result.get("data")

            if not isinstance(data, dict):
                raise ShopifyAPIError(
                    "Shopify response does not contain valid data."
                )

            return data

        raise ShopifyRetryableError("Shopify GraphQL request kept failing.")

    # --------------------------------------------------
    # CONNECTION TEST
    # --------------------------------------------------

    def test_connection(self):

        data = self.graphql(
            """
            query ShopifyConnectionTest {
                shop {
                    name
                    myshopifyDomain
                }
            }
            """
        )

        shop = data.get("shop")

        if not isinstance(shop, dict) or not shop.get("name"):
            raise ShopifyAPIError(
                "Shopify did not return shop information."
            )

        return shop
