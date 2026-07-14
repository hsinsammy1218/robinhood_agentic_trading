"""Redaction of sensitive values before anything is written to the audit logs.

Two layers of protection:

1. Key-name matching - any dict key whose name looks like a secret or identifier is replaced.
2. Value pattern matching - free-text values are scrubbed for emails, SSN-like patterns, bearer
   tokens, JWTs, and long opaque secrets.

The goal is that tokens, API keys, session cookies, account numbers, and personal identifiers
never reach disk, even when an upstream MCP payload is logged verbatim into ``raw_payload_redacted``.
"""

from __future__ import annotations

import re
from typing import Any

REDACTED_SECRET = "[REDACTED_SECRET]"
REDACTED_ACCOUNT = "[REDACTED_ACCOUNT]"
REDACTED_PII = "[REDACTED_PII]"

# Key fragments that indicate a credential/token. Matched case-insensitively as substrings.
_SECRET_KEY_FRAGMENTS = (
    "access_token",
    "refresh_token",
    "id_token",
    "bearer",
    "authorization",
    "auth_token",
    "session",
    "cookie",
    "api_key",
    "apikey",
    "secret",
    "password",
    "passwd",
    "private_key",
)

# Key fragments that indicate an account or personal identifier.
_ACCOUNT_KEY_FRAGMENTS = (
    "account_number",
    "rhs_account_number",
    "rhs_account",
    "account_id",
    "acct_number",
)

# Exact key names treated as account identifiers (avoids redacting account_value, etc.).
_ACCOUNT_EXACT_KEYS = frozenset({"account", "acct", "rhs_account"})

_PII_KEY_FRAGMENTS = (
    "ssn",
    "social_security",
    "address",
    "street",
    "date_of_birth",
    "dob",
    "phone",
    "email",
)

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_SSN_RE = re.compile(r"\b\d{3}-\d{2}-\d{4}\b")
_BEARER_RE = re.compile(r"Bearer\s+\S+", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]+\.eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\b")
_LONG_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_\-]{40,}\b")


def _classify_key(key: str) -> str | None:
    lowered = key.lower()
    if any(frag in lowered for frag in _SECRET_KEY_FRAGMENTS):
        return REDACTED_SECRET
    if lowered in _ACCOUNT_EXACT_KEYS or any(
        frag in lowered for frag in _ACCOUNT_KEY_FRAGMENTS
    ):
        return REDACTED_ACCOUNT
    if any(frag in lowered for frag in _PII_KEY_FRAGMENTS):
        return REDACTED_PII
    return None


def _scrub_text(value: str) -> str:
    value = _BEARER_RE.sub(REDACTED_SECRET, value)
    value = _JWT_RE.sub(REDACTED_SECRET, value)
    value = _LONG_TOKEN_RE.sub(REDACTED_SECRET, value)
    value = _EMAIL_RE.sub(REDACTED_PII, value)
    value = _SSN_RE.sub(REDACTED_PII, value)
    return value


def redact(value: Any) -> Any:
    """Return a deep copy of ``value`` with sensitive content removed.

    Dicts and lists are walked recursively. A redacted key wins regardless of the value's type,
    so a nested token object is replaced wholesale rather than partially serialized.
    """

    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, inner in value.items():
            replacement = _classify_key(str(key))
            if replacement is not None:
                result[key] = replacement
            else:
                result[key] = redact(inner)
        return result
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return _scrub_text(value)
    return value
