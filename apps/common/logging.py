"""Log formatting (V2-17): JSON lines in production, readable lines in development.

Both formatters redact the final text (message, extra fields, traceback) with
``apps.common.redaction.redact``. ``ContextFilter`` adds the fields bound with
``bind_log_context`` (request_id, event_id, shop_id, topic, attempt, ...).
"""

import json
import logging
from datetime import UTC, datetime

from apps.common.log_context import get_log_context
from apps.common.redaction import redact

# Attributes every LogRecord has; anything else came in through `extra=`.
# "request" (Django's HttpRequest on django.request records) is left out: it is
# not serialisable and its repr can carry query strings.
_STANDARD_ATTRS = set(vars(logging.makeLogRecord({}))) | {
    "message",
    "asctime",
    "log_context",
    "request",
}


class ContextFilter(logging.Filter):
    def filter(self, record):
        context = get_log_context()
        # Django logs 4xx/5xx (django.request) after the middleware has returned,
        # outside the bound context; the record carries the request instead.
        request = getattr(record, "request", None)
        if request is not None:
            request_id = getattr(request, "request_id", None)
            if request_id and "request_id" not in context:
                context["request_id"] = request_id
        record.log_context = context
        return True


def _fields(record):
    fields = dict(getattr(record, "log_context", None) or {})
    for key, value in vars(record).items():
        if key not in _STANDARD_ATTRS and not key.startswith("_"):
            fields[key] = value
    return fields


def _safe_value(value):
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return redact(value)


class JsonFormatter(logging.Formatter):
    def format(self, record):
        entry = {
            "timestamp": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        for key, value in _fields(record).items():
            entry.setdefault(key, _safe_value(value))
        if record.exc_info:
            entry["exception"] = redact(self.formatException(record.exc_info))
        return json.dumps(entry, default=str)


class ConsoleFormatter(logging.Formatter):
    def __init__(self):
        super().__init__("{asctime} {levelname} {name}: {message}", style="{")

    def format(self, record):
        line = super().format(record)
        fields = _fields(record)
        if fields:
            line += "  [" + " ".join(f"{k}={v}" for k, v in fields.items()) + "]"
        return redact(line)
