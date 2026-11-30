from django.contrib.auth import get_user_model
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase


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
