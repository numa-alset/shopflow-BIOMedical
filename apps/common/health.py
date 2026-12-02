"""Liveness and readiness probes (V2-27).

Answered by middleware at the very top of the stack, before host validation
(probes hit localhost or a container IP, which is not in ALLOWED_HOSTS) and
before the HTTPS redirect (probes speak plain HTTP inside the network).
They need no authentication, are not throttled, and are not request-logged.

- ``/healthz``: the process is up. Touches nothing else (liveness).
- ``/readyz``: the database answers and every migration is applied
  (readiness: send traffic here only when this is 200).
"""

import logging

from django.db import DEFAULT_DB_ALIAS, connections
from django.db.migrations.executor import MigrationExecutor
from django.http import JsonResponse

logger = logging.getLogger(__name__)

HEALTH_PATHS = frozenset({"/healthz", "/readyz"})


def _database_ready():
    connection = connections[DEFAULT_DB_ALIAS]
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        executor = MigrationExecutor(connection)
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
    except Exception as error:  # any DB failure means "not ready"
        logger.warning("Readiness check: database unavailable (%s)", type(error).__name__)
        return False, "database unavailable"
    if pending:
        return False, f"{len(pending)} migration(s) not applied"
    return True, "ok"


class HealthCheckMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        path = request.path_info.rstrip("/") or "/"
        if path not in HEALTH_PATHS or request.method not in ("GET", "HEAD"):
            return self.get_response(request)

        if path == "/healthz":
            return JsonResponse({"status": "ok"})

        ready, detail = _database_ready()
        return JsonResponse(
            {"status": "ok" if ready else "unavailable", "detail": detail},
            status=200 if ready else 503,
        )
