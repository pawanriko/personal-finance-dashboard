"""Security regression tests: rate limiting, password validation,
fail-closed settings, and transport security headers."""

import json
import os
import subprocess
import sys
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, override_settings
from rest_framework.test import APIClient

from .tests import ApiTestCase

User = get_user_model()

BASE_DIR = Path(__file__).resolve().parent.parent


class RegisterPasswordValidationTests(ApiTestCase):
    def _register(self, username, password):
        return self.anon.post(
            "/api/auth/register/",
            {"username": username, "password": password},
            format="json",
        )

    def test_common_password_rejected(self):
        res = self._register("dave", "password123")
        self.assertEqual(res.status_code, 400)
        self.assertIn("password", res.data)
        self.assertFalse(User.objects.filter(username="dave").exists())

    def test_numeric_password_rejected(self):
        res = self._register("erin", "83726154")
        self.assertEqual(res.status_code, 400)
        self.assertIn("password", res.data)

    def test_password_similar_to_username_rejected(self):
        res = self._register("financeuser", "financeuser1")
        self.assertEqual(res.status_code, 400)
        self.assertIn("password", res.data)


class AuthRateLimitTests(ApiTestCase):
    def test_login_throttled_after_10_attempts_per_minute(self):
        for _ in range(10):
            res = self.anon.post(
                "/api/auth/login/",
                {"username": "alice", "password": "wrong"},
                format="json",
            )
            self.assertEqual(res.status_code, 400)
        res = self.anon.post(
            "/api/auth/login/",
            {"username": "alice", "password": "wrong"},
            format="json",
        )
        self.assertEqual(res.status_code, 429)
        self.assertIn("Retry-After", res.headers)

    def test_signup_throttled_after_5_attempts_per_minute(self):
        for _ in range(5):
            res = self.anon.post(
                "/api/auth/register/",
                {"username": "alice", "password": "correct-horse-battery-42"},
                format="json",
            )
            self.assertEqual(res.status_code, 400)  # duplicate username
        res = self.anon.post(
            "/api/auth/register/",
            {"username": "alice", "password": "correct-horse-battery-42"},
            format="json",
        )
        self.assertEqual(res.status_code, 429)

    def test_password_reset_request_throttled_after_5_per_minute(self):
        # Generic 200 either way (no account probing), but throttling
        # caps reset-mail flooding per IP.
        for _ in range(5):
            res = self.anon.post(
                "/api/auth/password-reset/",
                {"email": "alice@example.com"},
                format="json",
            )
            self.assertEqual(res.status_code, 200)
        res = self.anon.post(
            "/api/auth/password-reset/",
            {"email": "alice@example.com"},
            format="json",
        )
        self.assertEqual(res.status_code, 429)

    def test_password_reset_confirm_throttled_after_10_per_minute(self):
        for _ in range(10):
            res = self.anon.post(
                "/api/auth/password-reset/confirm/",
                {"uid": "bad", "token": "bad", "password": "correct-horse-42"},
                format="json",
            )
            self.assertEqual(res.status_code, 400)
        res = self.anon.post(
            "/api/auth/password-reset/confirm/",
            {"uid": "bad", "token": "bad", "password": "correct-horse-42"},
            format="json",
        )
        self.assertEqual(res.status_code, 429)

    def test_csv_import_throttled_after_30_per_hour(self):
        csv_text = "Date,Description,Amount\n2026-11-05,BigBasket,-120.50\n"
        for _ in range(30):
            res = self.client_a.post(
                "/api/csv-imports/",
                {
                    "account": self.checking.id,
                    "file": SimpleUploadedFile(
                        "txns.csv", csv_text.encode(), content_type="text/csv"
                    ),
                },
                format="multipart",
            )
            self.assertEqual(res.status_code, 201)
        res = self.client_a.post(
            "/api/csv-imports/",
            {
                "account": self.checking.id,
                "file": SimpleUploadedFile(
                    "txns.csv", csv_text.encode(), content_type="text/csv"
                ),
            },
            format="multipart",
        )
        self.assertEqual(res.status_code, 429)


class TransportSecurityTests(ApiTestCase):
    @override_settings(
        SECURE_HSTS_SECONDS=3600,
        SECURE_HSTS_INCLUDE_SUBDOMAINS=False,
        SECURE_HSTS_PRELOAD=False,
        SECURE_SSL_REDIRECT=False,
    )
    def test_hsts_header_on_https_response(self):
        res = APIClient().get("/api/auth/csrf/", secure=True)
        self.assertEqual(res.headers.get("Strict-Transport-Security"), "max-age=3600")

    @override_settings(SECURE_SSL_REDIRECT=True)
    def test_http_redirects_to_https_when_enabled(self):
        res = APIClient().get("/api/auth/csrf/")
        self.assertEqual(res.status_code, 301)
        self.assertTrue(res.headers["Location"].startswith("https://"))


class FailClosedSettingsTests(SimpleTestCase):
    """Import finance.settings in a subprocess under different env."""

    def _import_settings(self, **env_overrides):
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("DJANGO_") and k != "DATABASE_URL"
        }
        env.update(env_overrides)
        code = (
            "import json, finance.settings as s;"
            "print(json.dumps({"
            "'DEBUG': s.DEBUG,"
            "'SECURE_SSL_REDIRECT': s.SECURE_SSL_REDIRECT,"
            "'SECURE_HSTS_SECONDS': s.SECURE_HSTS_SECONDS,"
            "'SECURE_HSTS_INCLUDE_SUBDOMAINS': s.SECURE_HSTS_INCLUDE_SUBDOMAINS,"
            "'SECURE_HSTS_PRELOAD': s.SECURE_HSTS_PRELOAD,"
            "'SECRET_IS_DEV_FALLBACK': s.SECRET_KEY.startswith('django-insecure-'),"
            "}))"
        )
        return subprocess.run(
            [sys.executable, "-c", code],
            cwd=BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_no_secret_and_no_debug_fails_to_boot(self):
        result = self._import_settings()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DJANGO_SECRET_KEY", result.stderr)

    def test_dev_fallback_only_with_explicit_debug(self):
        result = self._import_settings(DJANGO_DEBUG="true")
        self.assertEqual(result.returncode, 0, result.stderr)
        values = json.loads(result.stdout)
        self.assertTrue(values["DEBUG"])
        self.assertTrue(values["SECRET_IS_DEV_FALLBACK"])
        self.assertFalse(values["SECURE_SSL_REDIRECT"])
        self.assertEqual(values["SECURE_HSTS_SECONDS"], 0)

    def test_production_defaults_fail_closed(self):
        result = self._import_settings(
            DJANGO_SECRET_KEY="test-only-secret-value-for-settings-import"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        values = json.loads(result.stdout)
        self.assertFalse(values["DEBUG"])
        self.assertFalse(values["SECRET_IS_DEV_FALLBACK"])
        self.assertTrue(values["SECURE_SSL_REDIRECT"])
        self.assertEqual(values["SECURE_HSTS_SECONDS"], 3600)
        self.assertFalse(values["SECURE_HSTS_INCLUDE_SUBDOMAINS"])
        self.assertFalse(values["SECURE_HSTS_PRELOAD"])

    def test_insecure_secret_rejected_in_production(self):
        result = self._import_settings(
            DJANGO_SECRET_KEY="django-insecure-dev-only-change-me-in-production"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DJANGO_SECRET_KEY", result.stderr)
