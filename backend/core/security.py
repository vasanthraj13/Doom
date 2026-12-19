from __future__ import annotations

import hashlib
import os
import re
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

_UID_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")
_FIREBASE_JWKS_URL = (
    "https://www.googleapis.com/service_accounts/v1/jwk/"
    "securetoken@system.gserviceaccount.com"
)

_firebase_app: Any = None
_jwks_client: Any = None
_verified_token_cache: dict[str, tuple[float, AuthenticatedUser]] = {}
_verified_token_cache_lock = threading.Lock()
_VERIFIED_TOKEN_CACHE_MAX = 512


class AuthError(Exception):
    """Raised when Firebase authentication, authorization, or Workspace tokens fail."""

    def __init__(self, message: str, status_code: int = 401, code: str = "UNAUTHORIZED") -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


@dataclass(frozen=True)
class AuthenticatedUser:
    uid: str
    email: str | None
    email_verified: bool
    name: str | None = None


def _get_project_id() -> str:
    try:
        from backend.config import get_settings

        project_id = get_settings().firebase_project_id
        if project_id:
            return project_id
    except Exception:
        pass
    return os.getenv("FIREBASE_PROJECT_ID", "gen-lang-client-0058566544").strip()


def _ensure_firebase_admin() -> Any:
    global _firebase_app
    import firebase_admin
    from firebase_admin import auth as fb_auth

    if _firebase_app is None:
        try:
            _firebase_app = firebase_admin.get_app()
        except ValueError:
            _firebase_app = firebase_admin.initialize_app(
                options={"projectId": _get_project_id()}
            )
    return fb_auth


def _get_jwks_client() -> Any:
    global _jwks_client
    from jwt import PyJWKClient

    if _jwks_client is None:
        try:
            _jwks_client = PyJWKClient(
                _FIREBASE_JWKS_URL,
                cache_jwk_set=True,
                lifespan=3600,
            )
        except TypeError:
            # Older PyJWT versions do not support cache_jwk_set/lifespan.
            _jwks_client = PyJWKClient(_FIREBASE_JWKS_URL)
    return _jwks_client


def prewarm_auth() -> None:
    """Best-effort startup warmup to reduce first-request auth latency."""
    try:
        _ensure_firebase_admin()
    except Exception:
        pass
    try:
        client = _get_jwks_client()
        # Fetch keys once so first real token verify does not pay JWKS RTT.
        get_keys = getattr(client, "get_signing_keys", None)
        if callable(get_keys):
            get_keys()
    except Exception:
        pass


def _verify_via_jwks(token: str, project_id: str) -> dict[str, Any]:
    import jwt

    client = _get_jwks_client()
    signing_key = client.get_signing_key_from_jwt(token)
    return jwt.decode(
        token,
        signing_key.key,
        algorithms=["RS256"],
        audience=project_id,
        issuer=f"https://securetoken.google.com/{project_id}",
    )


def _raise_jwt_error(exc: Exception, project_id: str) -> None:
    msg = str(exc).lower()
    if "expired" in msg:
        raise AuthError("Firebase ID token has expired. Please sign in again.", 401, "TOKEN_EXPIRED") from exc
    if "audience" in msg:
        raise AuthError(f"Invalid token audience (expected {project_id}).", 401, "INVALID_AUDIENCE") from exc
    if "issuer" in msg:
        raise AuthError("Invalid token issuer.", 401, "INVALID_ISSUER") from exc
    raise AuthError("Invalid or expired Firebase ID token.", 401, "UNAUTHORIZED") from exc


def _token_cache_key(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _get_cached_user(token: str) -> AuthenticatedUser | None:
    key = _token_cache_key(token)
    now = time.time()
    with _verified_token_cache_lock:
        entry = _verified_token_cache.get(key)
        if entry is None:
            return None
        exp, user = entry
        # Refresh a minute before expiry so we never reuse a stale token.
        if exp - 60 <= now:
            _verified_token_cache.pop(key, None)
            return None
        return user


def _cache_user(token: str, decoded: dict[str, Any], user: AuthenticatedUser) -> None:
    try:
        exp = float(decoded.get("exp", 0))
    except Exception:
        return
    if exp <= time.time() + 60:
        return
    key = _token_cache_key(token)
    with _verified_token_cache_lock:
        if len(_verified_token_cache) >= _VERIFIED_TOKEN_CACHE_MAX:
            # Drop oldest-expiring entries first (cheap bounded cache).
            for old_key, _ in sorted(
                _verified_token_cache.items(), key=lambda kv: kv[1][0]
            )[: max(1, _VERIFIED_TOKEN_CACHE_MAX // 8)]:
                _verified_token_cache.pop(old_key, None)
        _verified_token_cache[key] = (exp, user)


def verify_firebase_token(id_token: str) -> AuthenticatedUser:
    """Verify Firebase ID token signature/claims and strictly enforce email_verified=True."""
    token = (id_token or "").strip()
    if not token or len(token) > 8192:
        raise AuthError("Authentication token is missing or malformed.", 401, "UNAUTHORIZED")

    cached = _get_cached_user(token)
    if cached is not None:
        return cached

    project_id = _get_project_id()
    if not project_id:
        raise AuthError("FIREBASE_PROJECT_ID is not configured.", 500, "CONFIG_ERROR")

    decoded: dict[str, Any]
    try:
        fb_auth = _ensure_firebase_admin()
        decoded = fb_auth.verify_id_token(token, check_revoked=False)
    except AuthError:
        raise
    except Exception:
        try:
            decoded = _verify_via_jwks(token, project_id)
        except AuthError:
            raise
        except Exception as jwks_exc:
            _raise_jwt_error(jwks_exc, project_id)

    uid = str(decoded.get("sub") or decoded.get("uid") or "").strip()
    if not uid or not _UID_PATTERN.match(uid):
        raise AuthError("Invalid user identity in token.", 401, "UNAUTHORIZED")

    email = decoded.get("email")
    email_verified = decoded.get("email_verified") is True
    if not email_verified:
        raise AuthError("Verified Google account email is required.", 403, "EMAIL_NOT_VERIFIED")

    user = AuthenticatedUser(
        uid=uid,
        email=str(email) if email else None,
        email_verified=email_verified,
        name=str(decoded["name"]) if decoded.get("name") else None,
    )
    _cache_user(token, decoded, user)
    return user


def assert_owner(authenticated_uid: str, target_owner_uid: str) -> None:
    """Enforce strict tenant ownership (IDOR protection)."""
    if (
        not authenticated_uid
        or not target_owner_uid
        or not _UID_PATTERN.match(authenticated_uid)
        or authenticated_uid != target_owner_uid
    ):
        raise AuthError("Forbidden: access denied for requested resource.", 403, "FORBIDDEN")


def extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization:
        return None
    match = re.match(r"^Bearer\s+([^\s]+)$", authorization.strip(), re.IGNORECASE)
    return match.group(1) if match else None


def validate_workspace_token(token: str | None) -> str:
    cleaned = (token or "").strip()
    if not cleaned or len(cleaned) > 4096 or any(ch.isspace() for ch in cleaned):
        raise AuthError(
            "Google Workspace access token is required. Please reconnect Google Workspace.",
            401,
            "WORKSPACE_AUTH_REQUIRED",
        )
    return cleaned


class RateLimitExceeded(Exception):
    """Raised when a user exceeds a sliding-window rate limit."""

    def __init__(self, retry_after_seconds: float, bucket: str) -> None:
        self.retry_after_seconds = max(0.1, retry_after_seconds)
        self.bucket = bucket
        super().__init__(
            f"Rate limit exceeded for {bucket}. Retry in {self.retry_after_seconds:.1f}s."
        )


class PerUserRateLimiter:
    """Thread-safe sliding-window rate limiter keyed by (uid, bucket)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._events: dict[tuple[str, str], deque[float]] = defaultdict(deque)

    def check(
        self,
        uid: str,
        bucket: str,
        limit: int,
        window_seconds: float,
        now: float | None = None,
    ) -> None:
        current = time.monotonic() if now is None else now
        cutoff = current - window_seconds
        key = (uid, bucket)

        with self._lock:
            queue = self._events[key]
            while queue and queue[0] <= cutoff:
                queue.popleft()

            if len(queue) >= limit:
                retry_after = (queue[0] + window_seconds) - current
                raise RateLimitExceeded(retry_after_seconds=retry_after, bucket=bucket)

            queue.append(current)

    def reset(self, uid: str | None = None) -> None:
        with self._lock:
            if uid is None:
                self._events.clear()
            else:
                for key in [k for k in self._events if k[0] == uid]:
                    del self._events[key]


rate_limiter = PerUserRateLimiter()
