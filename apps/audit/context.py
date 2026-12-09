"""Request details for audit entries (V2-20).

Services call ``apps.audit.services.record`` without a request object. The
client IP and request ID of the current request are bound here by
``AuditContextMiddleware`` and read back when an entry is written.
"""

import ipaddress
from contextlib import contextmanager
from contextvars import ContextVar

from rest_framework.throttling import BaseThrottle

_audit_context = ContextVar("audit_context", default=None)


def get_audit_context():
    return dict(_audit_context.get() or {})


@contextmanager
def bind_audit_context(**fields):
    token = _audit_context.set({**get_audit_context(), **fields})
    try:
        yield
    finally:
        _audit_context.reset(token)


def client_ip(request):
    """Client IP, honouring ``REST_FRAMEWORK["NUM_PROXIES"]`` like the throttles do
    (X-Forwarded-For is only trusted for our own proxies)."""
    ip = (BaseThrottle().get_ident(request) or "").strip()
    try:
        return str(ipaddress.ip_address(ip))
    except ValueError:
        return None


class AuditContextMiddleware:
    """Bind the client IP and request ID to every audit entry written while
    the request runs. Must come after ``RequestIdMiddleware``."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        with bind_audit_context(
            ip=client_ip(request),
            request_id=getattr(request, "request_id", ""),
        ):
            return self.get_response(request)
