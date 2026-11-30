import re

from django.core.exceptions import ValidationError


_SHOP_DOMAIN_PATTERN = re.compile(
    r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.myshopify\.com"
)


def normalize_shop_domain(value):
    """Return the canonical ``<store>.myshopify.com`` domain.

    Accepts either the bare store handle (``nordlicht``) or the full
    myshopify domain. Shopify sends the full domain in the
    ``X-Shopify-Shop-Domain`` webhook header, so storing the canonical form
    is what makes webhook-to-shop lookups reliable.
    """

    domain = (value or "").strip().lower()
    for prefix in ("https://", "http://"):
        if domain.startswith(prefix):
            domain = domain[len(prefix):]
    domain = domain.rstrip("/")
    if domain and not domain.endswith(".myshopify.com"):
        domain = f"{domain}.myshopify.com"
    if not _SHOP_DOMAIN_PATTERN.fullmatch(domain):
        raise ValidationError(
            f"'{value}' is not a valid Shopify store domain."
        )
    return domain
