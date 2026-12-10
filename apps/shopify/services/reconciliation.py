"""Inventory reconciliation: repair what webhooks missed (V2-23).

Shopify is the source of truth. ``reconcile_inventory(shop)`` pages through
every variant in Shopify and compares its total stock with ours:

- a different quantity is fixed with ``record_stock_change(source="reconciliation")``,
  so the correction shows up in the stock history;
- a variant whose stock changed locally while the run was reading (a webhook
  got there first) is left alone: our value is newer than what the run read;
- once the whole list has been read, products and variants Shopify no longer
  has are soft-deleted (V2-06). After a failure halfway the list is incomplete,
  so nothing is deleted; fixes already made are kept.

Every run is stored as a ``ReconciliationRun``. It runs nightly once Celery
Beat exists (``reconcile_all_shops``, V2-14) and on demand with
``manage.py reconcile_inventory``.
"""

import logging
import time

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils import timezone

from apps.audit import services as audit
from apps.common.redaction import redact
from apps.inventory.alerts import resolve_alerts_for_deleted_variants
from apps.inventory.models import InventoryMovement, ReconciliationRun
from apps.inventory.services import record_stock_change
from apps.products.models import Product, ProductVariant
from apps.shopify.client import ShopifyAPIError, ShopifyClient
from apps.shopify.services.product_deletion import soft_delete_product
from apps.shops.models import Shop

logger = logging.getLogger(__name__)

PAGE_SIZE = 100
_MAX_ERROR_LENGTH = 2000

VARIANTS_QUERY = """
query ReconcileVariants($first: Int!, $after: String) {
    productVariants(first: $first, after: $after) {
        nodes {
            id
            inventoryQuantity
            product {
                id
            }
        }
        pageInfo {
            hasNextPage
            endCursor
        }
    }
}
"""


class _Fix:
    FIXED = "fixed"
    UNCHANGED = "unchanged"
    SKIPPED_RECENT = "skipped_recent"


def iter_variant_pages(client):
    """Yield ``(read_at, nodes)`` per page of Shopify variants.

    ``read_at`` is taken just before the request: a local change after it is
    newer than anything on that page.
    """
    cursor = None
    while True:
        read_at = timezone.now()
        data = client.graphql(VARIANTS_QUERY, {"first": PAGE_SIZE, "after": cursor})
        connection = data.get("productVariants")
        if not isinstance(connection, dict) or not isinstance(connection.get("nodes"), list):
            raise ShopifyAPIError("Shopify returned an invalid variant list.")
        yield read_at, connection["nodes"]
        page_info = connection.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            return
        cursor = page_info.get("endCursor")
        if not cursor:
            raise ShopifyAPIError("Variant pagination returned no cursor.")


def _fix_quantity(variant_pk, quantity, read_at):
    """Set Shopify's quantity unless the variant changed after ``read_at``."""
    with transaction.atomic():
        variant = ProductVariant.objects.select_for_update().get(pk=variant_pk)
        if InventoryMovement.objects.filter(variant=variant, created_at__gte=read_at).exists():
            return _Fix.SKIPPED_RECENT
        movement = record_stock_change(
            variant, quantity, source=InventoryMovement.Source.RECONCILIATION
        )
    return _Fix.FIXED if movement else _Fix.UNCHANGED


def _check_page(run, nodes, read_at, local, seen_variants, seen_products):
    for node in nodes:
        if not isinstance(node, dict) or not node.get("id"):
            raise ShopifyAPIError("Shopify returned an invalid variant.")
        seen_variants.add(node["id"])
        product_id = (node.get("product") or {}).get("id")
        if product_id:
            seen_products.add(product_id)

        variant = local.get(node["id"])
        if variant is None:
            run.variants_unknown += 1
            continue
        run.variants_checked += 1

        quantity = node.get("inventoryQuantity")
        if quantity is None or quantity == variant.inventory_quantity:
            continue
        try:
            outcome = _fix_quantity(variant.pk, int(quantity), read_at)
        except Exception:
            run.variants_failed += 1
            logger.exception("Reconciliation could not fix variant %s", variant.pk)
            continue
        if outcome == _Fix.FIXED:
            run.variants_fixed += 1
        elif outcome == _Fix.SKIPPED_RECENT:
            run.variants_skipped_recent += 1


def _soft_delete_missing(run, shop, seen_variants, seen_products):
    """Soft-delete what Shopify no longer lists. Only rows older than the run:
    something created while we were reading may simply be past our cursor."""
    if not seen_variants:
        # An empty listing for a shop with a catalog is far more likely a Shopify
        # or permission problem than a shop that deleted everything.
        if ProductVariant.objects.alive().filter(shop=shop).exists():
            logger.warning(
                "Shopify listed no variants for shop %s; skipping deletions", shop.pk
            )
        return

    untouched = {"created_at__lt": run.started_at, "updated_at__lt": run.started_at}
    missing_products = (
        Product.objects.alive()
        .filter(shop=shop, **untouched)
        .exclude(shopify_product_id__in=seen_products)
        .values_list("shopify_product_id", flat=True)
    )
    for shopify_product_id in list(missing_products):
        result = soft_delete_product(shop, shopify_product_id, deleted_at=timezone.now())
        if result["action"] == "deleted":
            run.products_soft_deleted += 1
            run.variants_soft_deleted += result["variants_deleted"]

    now = timezone.now()
    missing_variants = (
        ProductVariant.objects.alive()
        .filter(shop=shop, **untouched)
        .exclude(shopify_variant_id__in=seen_variants)
    )
    variant_ids = list(missing_variants.values_list("pk", flat=True))
    run.variants_soft_deleted += missing_variants.update(
        is_deleted=True, deleted_at=now, updated_at=now
    )
    resolve_alerts_for_deleted_variants(variant_ids, now=now)


def _attention_reason(run):
    """Why a person should look at this run, or "" (V2-18 notifies on it)."""
    if run.status == ReconciliationRun.Status.FAILED:
        streak = settings.RECONCILIATION_ALERT_FAILURE_STREAK
        recent = list(
            ReconciliationRun.objects.filter(shop=run.shop)
            .exclude(status=ReconciliationRun.Status.RUNNING)
            .order_by("-started_at", "-pk")
            .values_list("status", flat=True)[:streak]
        )
        if len(recent) >= streak and all(s == ReconciliationRun.Status.FAILED for s in recent):
            return f"Reconciliation failed {streak} times in a row."
        return ""
    if run.variants_fixed >= settings.RECONCILIATION_ALERT_FIX_THRESHOLD:
        return f"Reconciliation fixed {run.variants_fixed} variants (webhooks may be missing)."
    return ""


def _finish(run, started, status, error=""):
    run.status = status
    run.error = redact(error)[:_MAX_ERROR_LENGTH] if error else ""
    run.finished_at = timezone.now()
    run.duration_ms = round((time.monotonic() - started) * 1000)
    run.save()
    run.attention_reason = _attention_reason(run)
    if run.attention_reason:
        run.save(update_fields=["attention_reason"])
        logger.warning("Reconciliation needs attention: %s", run.attention_reason)


def _summary(run):
    return {
        "run_id": run.pk,
        "status": run.status,
        "checked": run.variants_checked,
        "fixed": run.variants_fixed,
        "failed": run.variants_failed,
        "skipped_recent": run.variants_skipped_recent,
        "unknown": run.variants_unknown,
        "products_soft_deleted": run.products_soft_deleted,
        "variants_soft_deleted": run.variants_soft_deleted,
        "duration_ms": run.duration_ms,
    }


def reconcile_inventory(shop, *, trigger=ReconciliationRun.Trigger.SCHEDULED, actor=None,
                        client=None):
    """Compare ``shop``'s stock with Shopify, fix differences, return the run.

    Never raises for Shopify or configuration errors: the run is stored as
    ``failed`` with the error. Manual runs are audited (V2-20).
    """
    started = time.monotonic()
    run = ReconciliationRun.objects.create(
        shop=shop,
        trigger=trigger,
        triggered_by=actor if getattr(actor, "is_authenticated", False) else None,
        started_at=timezone.now(),
    )
    logger.info("Reconciliation started: shop=%s run=%s", shop.pk, run.pk)

    try:
        client = client or ShopifyClient(shop=shop)
        local = {
            variant.shopify_variant_id: variant
            for variant in ProductVariant.objects.alive().filter(shop=shop).only(
                "pk", "shopify_variant_id", "inventory_quantity"
            )
        }
        seen_variants, seen_products = set(), set()
        for read_at, nodes in iter_variant_pages(client):
            _check_page(run, nodes, read_at, local, seen_variants, seen_products)
        _soft_delete_missing(run, shop, seen_variants, seen_products)
    except (ShopifyAPIError, ImproperlyConfigured) as error:
        _finish(run, started, ReconciliationRun.Status.FAILED, str(error))
        logger.warning("Reconciliation failed: shop=%s run=%s: %s", shop.pk, run.pk, run.error)
    except Exception as error:
        # A bug, not an outside failure: record it so the run doesn't stay "running".
        _finish(run, started, ReconciliationRun.Status.FAILED, f"{type(error).__name__}: {error}")
        raise
    else:
        _finish(run, started, ReconciliationRun.Status.SUCCEEDED)
        logger.info("Reconciliation finished: %s", _summary(run))

    if trigger == ReconciliationRun.Trigger.MANUAL:
        audit.record(
            audit.Action.RECONCILIATION_RUN,
            actor=actor,
            shop=shop,
            entity=run,
            after=_summary(run),
        )
    return run


def reconcile_all_shops():
    """Nightly job (Celery Beat, V2-14): one run per active, connected shop."""
    shops = Shop.objects.filter(
        is_active=True, shopify_connection_status=Shop.ShopifyConnectionStatus.CONNECTED
    ).order_by("pk")
    return [reconcile_inventory(shop) for shop in shops]
