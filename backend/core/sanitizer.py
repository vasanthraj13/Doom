from __future__ import annotations

import re
from typing import Any

_SCRIPT_BLOCK_RE = re.compile(r"<script\b[^<]*(?:(?!</script>)<[^<]*)*</script>", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_MULTI_WS_RE = re.compile(r"\s+")

_SENSITIVE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"Bearer\s+[A-Za-z0-9._\-~+/]+=*", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"\bya29\.[A-Za-z0-9._\-]+"), "[REDACTED_OAUTH_TOKEN]"),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}"), "[REDACTED_API_KEY]"),
    (
        re.compile(
            r"(?i)\b(GEMINI_API_KEY|GOOGLE_API_KEY|API_KEY|ACCESS_TOKEN|ID_TOKEN|TOKEN|PASSWORD|SECRET)\s*[:=]\s*[^\s,;\"']+"
        ),
        r"\1=[REDACTED]",
    ),
    (
        re.compile(r"(?i)([?&](?:key|token|access_token|id_token|api_key|secret)=)[^&\s]+"),
        r"\1[REDACTED]",
    ),
]

_SAFE_DEEP_LINK_RE = re.compile(r"^(https?:|tel:|sms:|mailto:|vscode:)", re.IGNORECASE)


def sanitize_plain_text(value: Any, max_length: int = 4000) -> str:
    """Strip scripts, HTML tags, and control characters from untrusted text."""
    raw = value if isinstance(value, str) else ("" if value is None else str(value))
    cleaned = _SCRIPT_BLOCK_RE.sub("", raw)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    cleaned = _CONTROL_CHAR_RE.sub("", cleaned)
    cleaned = _MULTI_WS_RE.sub(" ", cleaned).strip()
    return cleaned[:max_length]


def redact_sensitive_text(value: Any, max_length: int = 1000) -> str:
    """Redact tokens, API keys, and credential URL params before logging or returning errors."""
    text = sanitize_plain_text(value, max_length=max_length)
    for pattern, replacement in _SENSITIVE_PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def is_safe_deep_link(uri: str | None) -> bool:
    """Only allow safe outbound URI schemes for client device dispatch."""
    if not uri:
        return False
    return bool(_SAFE_DEEP_LINK_RE.match(uri.strip()))
