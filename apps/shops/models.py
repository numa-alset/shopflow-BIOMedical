from django.conf import settings
from django.db import models

from .domain import normalize_shop_domain
from .fields import EncryptedTextField


class Shop(models.Model):
    class ShopifyConnectionStatus(models.TextChoices):
        DISCONNECTED = "disconnected", "Disconnected"
        CONNECTED = "connected", "Connected"
        ERROR = "error", "Error"

    name = models.CharField(max_length=255)
    domain = models.CharField(max_length=255, unique=True)
    is_active = models.BooleanField(default=True)
    shopify_access_token = EncryptedTextField(blank=True, default="")
    shopify_token_expires_at = models.DateTimeField(null=True, blank=True)
    shopify_connection_status = models.CharField(
        max_length=12,
        choices=ShopifyConnectionStatus.choices,
        default=ShopifyConnectionStatus.DISCONNECTED,
    )
    shopify_last_checked_at = models.DateTimeField(null=True, blank=True)
    shopify_last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def clean(self):
        self.domain = normalize_shop_domain(self.domain)

    def save(self, *args, **kwargs):
        self.domain = normalize_shop_domain(self.domain)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class ShopMembership(models.Model):
    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        ADMIN = "admin", "Admin"
        STAFF = "staff", "Staff"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="shop_memberships",
    )
    shop = models.ForeignKey(
        Shop,
        on_delete=models.CASCADE,
        related_name="memberships",
    )
    role = models.CharField(max_length=10, choices=Role.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["shop__name", "user__username"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "shop"],
                name="unique_shop_membership",
            ),
        ]

    def __str__(self):
        return f"{self.user} - {self.shop} ({self.role})"
