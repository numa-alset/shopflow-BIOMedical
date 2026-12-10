"""Small query-parameter filters for the management API (no django-filter needed)."""

from datetime import datetime, time

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from rest_framework.exceptions import ValidationError


def parse_moment(value, *, name, end_of_day=False):
    """ISO date or datetime → aware datetime. A bare date means the start (or end) of it."""
    parsed = parse_datetime(value)
    if parsed is None:
        day = parse_date(value)
        if day is None:
            raise ValidationError({name: "Use an ISO date (2026-12-10) or datetime."})
        parsed = datetime.combine(day, time.max if end_of_day else time.min)
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed


def filter_choices(queryset, params, field, choices, *, param=None):
    """``?status=dead`` or ``?status=dead,retry`` restricted to known values."""
    param = param or field
    raw = params.get(param)
    if not raw:
        return queryset
    values = [v.strip() for v in raw.split(",") if v.strip()]
    unknown = sorted(set(values) - set(choices))
    if unknown:
        raise ValidationError({param: f"Unknown value(s): {', '.join(unknown)}."})
    return queryset.filter(**{f"{field}__in": values})


def filter_exact(queryset, params, field, *, param=None):
    param = param or field
    value = params.get(param)
    return queryset.filter(**{field: value}) if value else queryset


def filter_date_range(queryset, params, field, *, prefix):
    """``?<prefix>_after=…&<prefix>_before=…`` on ``field`` (both inclusive)."""
    after, before = params.get(f"{prefix}_after"), params.get(f"{prefix}_before")
    if after:
        queryset = queryset.filter(**{f"{field}__gte": parse_moment(after, name=f"{prefix}_after")})
    if before:
        moment = parse_moment(before, name=f"{prefix}_before", end_of_day=True)
        queryset = queryset.filter(**{f"{field}__lte": moment})
    return queryset
