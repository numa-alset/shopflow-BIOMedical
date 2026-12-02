"""Request ID for every request (V2-17)."""

import logging
import re
import time
import uuid

import sentry_sdk

from apps.common.log_context import bind_log_context

logger = logging.getLogger(__name__)

# Accept a load balancer's ID only if it is short and harmless (no header injection).
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class RequestIdMiddleware:
    """Take or create ``X-Request-ID``, bind it to all log lines of the request,
    return it in the response, and log one line per request."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        incoming = request.headers.get("X-Request-ID", "")
        request_id = incoming if _VALID_REQUEST_ID.fullmatch(incoming) else uuid.uuid4().hex
        request.request_id = request_id
        # Lets a Sentry issue be matched to its log lines (no-op without Sentry).
        sentry_sdk.set_tag("request_id", request_id)

        started = time.monotonic()
        with bind_log_context(request_id=request_id):
            response = self.get_response(request)
            logger.info(
                "%s %s %s",
                request.method,
                request.path,
                response.status_code,
                extra={
                    "method": request.method,
                    # Path only: query strings can carry personal data.
                    "path": request.path,
                    "status": response.status_code,
                    "duration_ms": round((time.monotonic() - started) * 1000, 1),
                },
            )
        response["X-Request-ID"] = request_id
        return response
