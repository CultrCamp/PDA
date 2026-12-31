"""Redaction helpers for mail errors and logs (ADR-021)."""

from __future__ import annotations

import re
from collections.abc import Iterable

REDACTED = "***"

_EMAIL_RE = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
)


def redact_address(address: str) -> str:
    """Return a fixed placeholder so an address never reaches a message or log."""
    del address
    return REDACTED


def redact_text(text: str, *, secrets: Iterable[str] = ()) -> str:
    """Replace known secrets and any email-shaped token with a placeholder."""
    redacted = text
    for secret in secrets:
        if secret:
            redacted = redacted.replace(secret, REDACTED)
    return _EMAIL_RE.sub(REDACTED, redacted)
