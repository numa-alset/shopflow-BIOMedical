"""Per-request / per-task fields added to every log line (V2-17).

    with bind_log_context(event_id=event.pk, topic=event.topic):
        logger.info("...")   # → carries event_id and topic

Backed by ``contextvars``, so it is safe with threads and async code.
"""

from contextlib import contextmanager
from contextvars import ContextVar

_log_context = ContextVar("log_context", default=None)


def get_log_context():
    return dict(_log_context.get() or {})


@contextmanager
def bind_log_context(**fields):
    token = _log_context.set({**get_log_context(), **fields})
    try:
        yield
    finally:
        _log_context.reset(token)
