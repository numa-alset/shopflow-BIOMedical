from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework.throttling import SimpleRateThrottle


class RegistrationPermissionTests(APITestCase):
    def setUp(self):
        self.url = reverse("register")

    def test_anonymous_user_cannot_register(self):
        response = self.client.post(
            self.url,
            {
                "username": "anonymous-created",
                "email": "anonymous@example.com",
                "password": "Strong-password-123",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_staff_user_can_register(self):
        admin = get_user_model().objects.create_superuser(
            username="registration-admin",
            email="registration-admin@example.com",
            password="test-password",
        )
        self.client.force_authenticate(user=admin)

        response = self.client.post(
            self.url,
            {
                "username": "managed-user",
                "email": "managed@example.com",
                "password": "Strong-password-123",
            },
            format="json",
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)


TEST_RATES = {"anon": "1000/min", "user": "1000/min", "login": "3/min", "token_refresh": "2/min"}


class AuthThrottleTests(APITestCase):
    """Login and token refresh have their own per-client limits (V2-26)."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        rates = patch.object(SimpleRateThrottle, "THROTTLE_RATES", TEST_RATES)
        rates.start()
        self.addCleanup(rates.stop)
        self.login_url = reverse("token_obtain_pair")
        self.refresh_url = reverse("token_refresh")

    def _login(self, **extra):
        return self.client.post(
            self.login_url, {"username": "nobody", "password": "wrong"}, format="json", **extra
        )

    def test_login_is_throttled_after_the_limit(self):
        for _ in range(3):
            self.assertEqual(self._login().status_code, status.HTTP_401_UNAUTHORIZED)

        response = self._login()

        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertIn("Retry-After", response.headers)

    def test_spoofed_forwarded_for_does_not_bypass_the_limit(self):
        # Without a configured proxy, X-Forwarded-For is client-controlled and must be ignored.
        for attempt in range(3):
            self._login(HTTP_X_FORWARDED_FOR=f"10.0.0.{attempt}")

        response = self._login(HTTP_X_FORWARDED_FOR="10.0.0.99")

        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_different_clients_are_limited_separately(self):
        for _ in range(3):
            self._login(REMOTE_ADDR="192.0.2.1")

        self.assertEqual(
            self._login(REMOTE_ADDR="192.0.2.1").status_code,
            status.HTTP_429_TOO_MANY_REQUESTS,
        )
        self.assertEqual(
            self._login(REMOTE_ADDR="192.0.2.2").status_code,
            status.HTTP_401_UNAUTHORIZED,
        )

    def test_behind_one_proxy_clients_are_identified_by_forwarded_for(self):
        proxy = {"REMOTE_ADDR": "10.1.1.1"}
        with override_settings(REST_FRAMEWORK={**settings.REST_FRAMEWORK, "NUM_PROXIES": 1}):
            for _ in range(3):
                self._login(HTTP_X_FORWARDED_FOR="198.51.100.7", **proxy)

            blocked = self._login(HTTP_X_FORWARDED_FOR="198.51.100.7", **proxy)
            other_client = self._login(HTTP_X_FORWARDED_FOR="198.51.100.8", **proxy)

        self.assertEqual(blocked.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        self.assertEqual(other_client.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_refresh_has_its_own_limit(self):
        for _ in range(4):
            self._login()  # exhaust the login bucket

        first = self.client.post(self.refresh_url, {"refresh": "invalid"}, format="json")
        self.client.post(self.refresh_url, {"refresh": "invalid"}, format="json")
        third = self.client.post(self.refresh_url, {"refresh": "invalid"}, format="json")

        self.assertEqual(first.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(third.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
