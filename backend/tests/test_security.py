from __future__ import annotations

import os
from pathlib import Path
import unittest
from unittest.mock import patch

from backend.core.sanitizer import (
    is_safe_deep_link,
    redact_sensitive_text,
    sanitize_plain_text,
)
from backend.core.security import (
    AuthError,
    PerUserRateLimiter,
    RateLimitExceeded,
    assert_owner,
    verify_firebase_token,
)

ROOT_DIR = Path(__file__).resolve().parent.parent.parent


class SecurityTests(unittest.TestCase):
    def test_backend_does_not_serve_frontend_files(self) -> None:
        try:
            from fastapi.testclient import TestClient
            from backend.main import create_app
        except ImportError:
            self.skipTest("fastapi not installed in current Python environment")

        client = TestClient(create_app())
        self.assertEqual(client.get("/").status_code, 404)
        self.assertEqual(client.get("/assets/index.js").status_code, 404)
        self.assertEqual(client.get("/health").status_code, 200)

    def test_frontend_src_contains_no_secrets_or_unsafe_sinks(self) -> None:
        src_dir = ROOT_DIR / "src"
        self.assertTrue(src_dir.is_dir())
        forbidden = (
            "GEMINI_API_KEY",
            "@google/genai",
            "dangerouslySetInnerHTML",
            "localStorage.setItem",
            "sessionStorage.setItem",
        )
        for path in src_dir.rglob("*"):
            if not path.is_file():
                continue
            content = path.read_text(encoding="utf-8")
            for marker in forbidden:
                self.assertNotIn(
                    marker,
                    content,
                    f"Forbidden marker {marker!r} found in {path.relative_to(ROOT_DIR)}",
                )

    def test_sanitize_plain_text_strips_xss_and_controls(self) -> None:
        dirty = 'Hello <script>alert("xss")</script><b>World</b>\x00\x07!'
        self.assertEqual(sanitize_plain_text(dirty), "Hello World !")

    def test_redact_sensitive_text_masks_tokens_keys_and_urls(self) -> None:
        raw = (
            "Auth failed Bearer abc.def.ghi token=secret123 "
            "https://api.example.com/v1?key=AIzaSyDummyKeyValue1234567890&access_token=ya29.AbCdEf"
        )
        redacted = redact_sensitive_text(raw)
        self.assertNotIn("abc.def.ghi", redacted)
        self.assertNotIn("secret123", redacted)
        self.assertNotIn("AIzaSyDummyKeyValue1234567890", redacted)
        self.assertNotIn("ya29.AbCdEf", redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_is_safe_deep_link_rejects_javascript_and_data_uris(self) -> None:
        self.assertTrue(is_safe_deep_link("tel:+15550192"))
        self.assertTrue(is_safe_deep_link("https://www.google.com/maps"))
        self.assertFalse(is_safe_deep_link("javascript:alert(1)"))
        self.assertFalse(is_safe_deep_link("data:text/html,<script>1</script>"))

    def test_assert_owner_enforces_idor_protection(self) -> None:
        assert_owner("user_abc", "user_abc")
        with self.assertRaises(AuthError) as ctx:
            assert_owner("user_abc", "user_xyz")
        self.assertEqual(ctx.exception.status_code, 403)
        with self.assertRaises(AuthError):
            assert_owner("", "user_abc")

    def test_verify_firebase_token_rejects_unverified_email(self) -> None:
        with patch(
            "backend.core.security._ensure_firebase_admin",
            side_effect=ImportError("no firebase_admin in test"),
        ), patch(
            "backend.core.security._verify_via_jwks",
            return_value={
                "sub": "uid_unverified_1",
                "email": "user@example.com",
                "email_verified": False,
            },
        ):
            with self.assertRaises(AuthError) as ctx:
                verify_firebase_token("mock.jwt.token.value")
            self.assertEqual(ctx.exception.status_code, 403)
            self.assertEqual(ctx.exception.code, "EMAIL_NOT_VERIFIED")

    def test_rate_limiter_blocks_burst_and_allows_recovery(self) -> None:
        limiter = PerUserRateLimiter()
        limiter.check("u1", "http", limit=2, window_seconds=10.0, now=100.0)
        limiter.check("u1", "http", limit=2, window_seconds=10.0, now=101.0)
        with self.assertRaises(RateLimitExceeded):
            limiter.check("u1", "http", limit=2, window_seconds=10.0, now=102.0)
        limiter.check("u1", "http", limit=2, window_seconds=10.0, now=111.0)

    def test_production_error_response_redacts_internal_exception(self) -> None:
        try:
            from fastapi.testclient import TestClient
            from backend.main import create_app
        except ImportError:
            self.skipTest("fastapi not installed in current Python environment")

        old_env = os.environ.get("ENV")
        os.environ["ENV"] = "production"
        try:
            from fastapi.routing import APIRoute
            from backend.config import get_settings

            get_settings.cache_clear()
            app = create_app()

            async def boom() -> None:
                raise RuntimeError("SUPER_SECRET_DB_PASSWORD_LEAK")

            app.router.routes.insert(0, APIRoute("/api/_boom", boom, methods=["GET"]))

            client = TestClient(app, raise_server_exceptions=False)
            resp = client.get("/api/_boom")
            self.assertEqual(resp.status_code, 500)
            body = resp.json()
            self.assertEqual(body["error"], "Internal server error")
            self.assertNotIn("SUPER_SECRET_DB_PASSWORD_LEAK", resp.text)
        finally:
            if old_env is None:
                os.environ.pop("ENV", None)
            else:
                os.environ["ENV"] = old_env
            from backend.config import get_settings

            get_settings.cache_clear()


if __name__ == "__main__":
    unittest.main()
