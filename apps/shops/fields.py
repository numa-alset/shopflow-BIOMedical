import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import models


class EncryptedTextField(models.TextField):
    def _fernet(self):
        key = getattr(settings, "SHOPIFY_TOKEN_ENCRYPTION_KEY", "")
        if not key:
            raise ImproperlyConfigured(
                "SHOPIFY_TOKEN_ENCRYPTION_KEY is not configured."
            )
        digest = hashlib.sha256(key.encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        if not value:
            return value
        return self._fernet().encrypt(value.encode("utf-8")).decode("ascii")

    def from_db_value(self, value, expression, connection):
        if not value:
            return value
        try:
            return self._fernet().decrypt(value.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeDecodeError, ValueError) as error:
            raise ImproperlyConfigured(
                "Could not decrypt a stored Shopify access token. "
                "Check SHOPIFY_TOKEN_ENCRYPTION_KEY."
            ) from error
