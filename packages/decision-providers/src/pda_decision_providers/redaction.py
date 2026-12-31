"""Sensitive data masking for decision adapter logs (ADR-022, NFR-03)."""

from __future__ import annotations

import hashlib
from typing import Any

_MASK = "***"


def mask_authorization(headers: dict[str, str]) -> dict[str, str]:
    return {
        key: (_MASK if key.lower() == "authorization" else value)
        for key, value in headers.items()
    }


def mask_features(
    features: dict[str, Any], pii_fields: tuple[str, ...]
) -> dict[str, Any]:
    masked: dict[str, Any] = {}
    for key, value in features.items():
        if key in pii_fields:
            masked[key] = _hash_value(value)
        else:
            masked[key] = value
    return masked


def _hash_value(value: Any) -> str:
    digest = hashlib.sha256(str(value).encode("utf-8")).hexdigest()
    return f"sha256:{digest[:16]}"
