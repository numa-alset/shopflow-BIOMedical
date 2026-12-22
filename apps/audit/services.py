"""Write audit entries (V2-20).

    from apps.audit import services as audit

    audit.record(
        "variant.minimum_stock_changed",
        actor=user,              # None → "system"
        shop=variant.shop,
        entity=variant,
        before={"minimum_stock": 5},
        after={"minimum_stock": 10},
    )

Call it from services, not views, inside the same transaction as the change
it describes: if the change rolls back, so does the entry. Values whose key
looks like a credential are replaced with ``[redacted]``, and every string
goes through ``apps.common.redaction.redact``.
"""

import logging
import re
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from apps.audit.context import get_audit_context
from apps.audit.models import AuditLog
from apps.common.log_context import get_log_context
from apps.common.redaction import redact

logger = logging.getLogger(__name__)

REDACTED = "[redacted]"

# Any key containing one of these words is masked, whatever its value.
_SECRET_KEY = re.compile(r"(?i)(token|secret|password|passwd|api_?key|credential|authorization)")


class Action:
    """Action names. Kept in one place so the API (V2-19) can filter by them."""

    SHOP_CREATED = "shop.created"
    SHOP_CONNECTION_TESTED = "shop.connection_tested"
    SHOP_DISCONNECTED = "shop.disconnected"
    SHOP_UNINSTALLED = "shop.uninstalled"
    MEMBERSHIP_ADDED = "membership.added"
    MEMBERSHIP_ROLE_CHANGED = "membership.role_changed"
    MEMBERSHIP_REMOVED = "membership.removed"
    MINIMUM_STOCK_CHANGED = "variant.minimum_stock_changed"
    CATALOG_SYNC = "catalog.sync"
    ORDER_SYNC = "orders.sync"
    RECONCILIATION_RUN = "inventory.reconciliation_run"
    SUBSCRIPTIONS_SYNCED = "webhook_subscriptions.synced"
    WEBHOOK_EVENT_REPLAYED = "webhook_event.replayed"
    NOTIFICATION_ROUTING_CHANGED = "notification_routing.changed"
    NOTIFICATION_RESENT = "notification.resent"


def _is_secret(key, value):
    # A flag or an empty value can't leak a credential ("has_token": True stays).
    if value is None or isinstance(value, bool):
        return False
    return bool(_SECRET_KEY.search(str(key)))


def mask_secrets(value):
    """Return a JSON-safe copy of ``value`` with credentials masked."""
    if isinstance(value, dict):
        return {
            str(key): REDACTED if _is_secret(key, item) else mask_secrets(item)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set)):
        return [mask_secrets(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, (Decimal, UUID)):
        return str(value)
    return redact(value)


def _actor(actor):
    """(user or None, label)."""
    if actor is None or not getattr(actor, "is_authenticated", False):
        return None, AuditLog.SYSTEM_ACTOR
    return actor, actor.get_username()


def record(
    action,
    *,
    actor=None,
    shop=None,
    entity=None,
    entity_type=None,
    entity_id=None,
    before=None,
    after=None,
):
    """Write one audit entry and return it.

    ``entity`` is a model instance; or pass ``entity_type`` / ``entity_id``.
    ``actor`` is the user who acted; ``None`` (or an anonymous user) is recorded
    as ``system``. IP and request ID come from the current request, if any.
    """
    if entity is not None:
        entity_type = entity_type or entity._meta.label_lower
        entity_id = entity.pk if entity_id is None else entity_id
    if not entity_type:
        raise ValueError("record() needs an entity or an entity_type.")

    user, label = _actor(actor)
    context = get_audit_context()
    request_id = context.get("request_id") or get_log_context().get("request_id") or ""

    entry = AuditLog.objects.create(
        actor=user,
        actor_label=label,
        shop=shop,
        action=action,
        entity_type=entity_type,
        entity_id="" if entity_id is None else str(entity_id),
        before=mask_secrets(before),
        after=mask_secrets(after),
        ip=context.get("ip"),
        request_id=str(request_id)[:64],
    )
    logger.info(
        "Audit: %s by %s on %s:%s",
        action,
        label,
        entry.entity_type,
        entry.entity_id,
        extra={"audit_id": entry.pk, "shop_id": getattr(shop, "pk", None)},
    )
    return entry


def changes(before, after):
    """Only the keys whose value differs: ``({"a": old}, {"a": new})``."""
    before, after = before or {}, after or {}
    keys = [key for key in {**before, **after} if before.get(key) != after.get(key)]
    return {key: before.get(key) for key in keys}, {key: after.get(key) for key in keys}
