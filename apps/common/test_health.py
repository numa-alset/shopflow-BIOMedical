"""Liveness and readiness probes (V2-27)."""

from unittest.mock import patch

from django.db.utils import OperationalError
from django.test import TestCase, override_settings

HEALTH = "apps.common.health"


class HealthzTests(TestCase):
    def test_liveness_is_ok_without_touching_the_database(self):
        with self.assertNumQueries(0):
            response = self.client.get("/healthz")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_trailing_slash_and_head_work(self):
        self.assertEqual(self.client.get("/healthz/").status_code, 200)
        self.assertEqual(self.client.head("/healthz").status_code, 200)

    def test_post_is_not_a_probe(self):
        self.assertNotEqual(self.client.post("/healthz").status_code, 200)


class ReadyzTests(TestCase):
    def test_ready_when_database_answers_and_migrations_are_applied(self):
        response = self.client.get("/readyz")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok", "detail": "ok"})

    def test_not_ready_when_the_database_is_down(self):
        with patch(f"{HEALTH}.connections") as connections:
            connections.__getitem__.return_value.cursor.side_effect = OperationalError("down")
            response = self.client.get("/readyz")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "database unavailable")

    def test_not_ready_while_migrations_are_pending(self):
        with patch(f"{HEALTH}.MigrationExecutor") as executor:
            executor.return_value.migration_plan.return_value = [("app", "0002"), ("app", "0003")]
            response = self.client.get("/readyz")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"], "2 migration(s) not applied")


@override_settings(ALLOWED_HOSTS=["api.example.com"], SECURE_SSL_REDIRECT=True)
class ProbeReachabilityTests(TestCase):
    """Probes come over plain HTTP from localhost or a container IP."""

    def test_probes_skip_host_validation_and_https_redirect(self):
        for path in ("/healthz", "/readyz"):
            with self.subTest(path=path):
                response = self.client.get(path, HTTP_HOST="10.0.0.7:8000")
                self.assertEqual(response.status_code, 200)

    def test_other_paths_still_get_host_validation(self):
        response = self.client.get("/api/products/", HTTP_HOST="10.0.0.7:8000")

        self.assertEqual(response.status_code, 400)

    def test_probes_need_no_authentication_and_are_not_request_logged(self):
        with self.assertNoLogs("apps.common.middleware", level="INFO"):
            response = self.client.get("/readyz", HTTP_HOST="localhost")

        self.assertEqual(response.status_code, 200)
