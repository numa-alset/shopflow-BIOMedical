from django.db import models


class SoftDeleteQuerySet(models.QuerySet):
    """Soft-deleted rows stay in the table (order history, restore) but are hidden
    from the catalog. The default manager deliberately returns *all* rows: the
    Shopify sync must find a deleted product to restore it, and a filtering default
    manager would make `update_or_create` collide with the unique constraints.
    Read paths call `.alive()`.
    """

    def alive(self):
        return self.filter(is_deleted=False)

    def deleted(self):
        return self.filter(is_deleted=True)


class Product(models.Model):

    shopify_product_id = models.CharField(
        max_length=100,
    )

    name = models.CharField(max_length=255)

    slug = models.SlugField(
        max_length=255,
    )

    description = models.TextField(blank=True)

    status = models.CharField(
        max_length=30,
        default="ACTIVE",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    # Shopify's product updatedAt from the last applied sync. An older copy of the
    # product (out-of-order delivery or a slow concurrent sync) is never applied.
    shopify_updated_at = models.DateTimeField(null=True, blank=True)

    shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="products",
    )

    # Set when Shopify deletes the product (products/delete). Cleared again if the
    # product shows up in a later sync. See SoftDeleteQuerySet.
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    objects = SoftDeleteQuerySet.as_manager()

    class Meta:
        ordering = ["name"]
        db_table = "products"
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "shopify_product_id"],
                condition=models.Q(shop__isnull=False),
                name="unique_shop_product_external_id",
            ),
            models.UniqueConstraint(
                fields=["shopify_product_id"],
                condition=models.Q(shop__isnull=True),
                name="unique_legacy_product_external_id",
            ),
            models.UniqueConstraint(
                fields=["shop", "slug"],
                condition=models.Q(shop__isnull=False),
                name="unique_shop_product_slug",
            ),
            models.UniqueConstraint(
                fields=["slug"],
                condition=models.Q(shop__isnull=True),
                name="unique_legacy_product_slug",
            ),
        ]

    def __str__(self):
        return self.name


class ProductVariant(models.Model):

    shopify_variant_id = models.CharField(
        max_length=100,
    )

    shopify_inventory_item_id = models.CharField(
        max_length=100,
        null=True,
        blank=True,
    )

    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="variants",
    )

    shop = models.ForeignKey(
        "shops.Shop",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="product_variants",
    )

    title = models.CharField(max_length=255)

    sku = models.CharField(
        max_length=100,
        blank=True,
        db_index=True,
    )

    price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
    )

    class InventoryPolicy(models.TextChoices):
        DENY = "DENY", "Stop selling at 0"
        CONTINUE = "CONTINUE", "Keep selling (can go negative)"

    # Total over all locations. Negative = oversold (Shopify kept selling).
    inventory_quantity = models.IntegerField(default=0)

    # Copied from Shopify on every product sync. An untracked item has no
    # meaningful quantity: no stock status, no alerts.
    inventory_tracked = models.BooleanField(default=True)
    inventory_policy = models.CharField(
        max_length=10,
        choices=InventoryPolicy.choices,
        default=InventoryPolicy.DENY,
    )

    # updated_at of the last applied inventory_levels/update (V2-07). An older
    # inventory event is skipped without calling Shopify.
    shopify_inventory_updated_at = models.DateTimeField(null=True, blank=True)

    minimum_stock = models.PositiveIntegerField(
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    # Set when the product is deleted in Shopify or Shopify no longer lists the variant.
    is_deleted = models.BooleanField(default=False, db_index=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    objects = SoftDeleteQuerySet.as_manager()

    class Meta:
        ordering = ["sku"]
        constraints = [
            models.UniqueConstraint(
                fields=["shop", "shopify_variant_id"],
                condition=models.Q(shop__isnull=False),
                name="unique_shop_variant_external_id",
            ),
            models.UniqueConstraint(
                fields=["shopify_variant_id"],
                condition=models.Q(shop__isnull=True),
                name="unique_legacy_variant_external_id",
            ),
            models.UniqueConstraint(
                fields=["shop", "shopify_inventory_item_id"],
                condition=models.Q(
                    shop__isnull=False,
                    shopify_inventory_item_id__isnull=False,
                ),
                name="unique_shop_inventory_item_external_id",
            ),
            models.UniqueConstraint(
                fields=["shopify_inventory_item_id"],
                condition=models.Q(
                    shop__isnull=True,
                    shopify_inventory_item_id__isnull=False,
                ),
                name="unique_legacy_inventory_item_external_id",
            ),
        ]

    def save(self, *args, **kwargs):
        if self.product_id:
            self.shop_id = self.product.shop_id
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.product.name} - {self.title}"

    @property
    def stock_status(self):
        """
        Calculate stock status using Shopify inventory
        and ERP minimum stock configuration.

        not_tracked → oversold (< 0) → out_of_stock (0) → not_configured
        → low_stock → normal
        """

        if not self.inventory_tracked:
            return "not_tracked"

        if self.inventory_quantity < 0:
            return "oversold"

        if self.inventory_quantity == 0:
            return "out_of_stock"

        if self.minimum_stock is None:
            return "not_configured"

        if self.inventory_quantity < self.minimum_stock:
            return "low_stock"

        return "normal"
