"""Per-client rate limits for the unauthenticated auth endpoints.

The client is identified by IP (``get_ident``). Which IP that is depends on
``REST_FRAMEWORK["NUM_PROXIES"]``: 0 means REMOTE_ADDR (X-Forwarded-For is
client-controlled and ignored); N > 0 means the address N hops back in
X-Forwarded-For, as appended by your own reverse proxies.
"""

from rest_framework.throttling import SimpleRateThrottle


class _ClientIPRateThrottle(SimpleRateThrottle):
    """Throttle by client IP for every request, authenticated or not."""

    def get_cache_key(self, request, view):
        return self.cache_format % {"scope": self.scope, "ident": self.get_ident(request)}


class LoginRateThrottle(_ClientIPRateThrottle):
    scope = "login"


class TokenRefreshRateThrottle(_ClientIPRateThrottle):
    scope = "token_refresh"
