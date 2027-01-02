"""Heartbeat payload, HMAC signatures, and secret loading for the external watchdog."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

INSTANCE_ID_PATTERN = r"^[a-zA-Z0-9._-]{1,64}$"
HEARTBEAT_SCHEMA_VERSION = 1
HEARTBEAT_SIGNATURE_HEADER = "X-PDA-Signature"
ALERT_SIGNATURE_HEADER = "X-PDA-Alert-Signature"
SIGNATURE_VERSION = "v1"
SIGNATURE_PREFIX = f"{SIGNATURE_VERSION}="
MAX_HEARTBEAT_BODY_BYTES = 4096
MIN_SECRET_BYTES = 32

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_SHA256_HEX_LENGTH = 64


class WatchdogSecretError(ValueError):
    """Raised when a watchdog secret file is missing, malformed, or too short."""


def ensure_utc_datetime(value: datetime) -> datetime:
    """Return an aware datetime normalized to UTC; reject naive values."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    return value.astimezone(UTC)


def validate_instance_id(value: str) -> str:
    """Validate an instance identifier against the shared heartbeat pattern."""
    if re.fullmatch(INSTANCE_ID_PATTERN, value) is None:
        raise ValueError("instance_id is invalid")
    return value


def require_https_url(url: str) -> str:
    """Return ``url`` only when it is an https URL without embedded credentials."""
    if any(character.isspace() for character in url):
        raise ValueError("url must not contain whitespace")
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.netloc or parsed.hostname is None:
        raise ValueError("url must use https://")
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("url must not include credentials")
    try:
        _ = parsed.port
    except ValueError:
        raise ValueError("url has an invalid port") from None
    return url


class Heartbeat(BaseModel):
    """Minimal authenticated heartbeat envelope with exactly five fields."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    instance_id: str = Field(pattern=INSTANCE_ID_PATTERN)
    schema_version: Literal[1]
    sequence: int = Field(ge=1)
    timestamp: datetime
    nonce: str = Field(pattern=r"^[0-9a-fA-F]{16,64}$")

    @field_validator("timestamp")
    @classmethod
    def _normalize_timestamp(cls, value: datetime) -> datetime:
        return ensure_utc_datetime(value)


def encode_heartbeat(heartbeat: Heartbeat) -> bytes:
    """Serialize a heartbeat to compact UTF-8 JSON bytes for signing."""
    payload = heartbeat.model_dump(mode="json")
    return json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def sign_body(secret: bytes, body: bytes) -> str:
    """Return ``v1=<hex>`` HMAC-SHA256 signature for ``body``."""
    if not secret:
        raise ValueError("signing secret must not be empty")
    digest = hmac.new(secret, body, hashlib.sha256).hexdigest()
    return f"{SIGNATURE_PREFIX}{digest}"


def verify_signature(secret: bytes, body: bytes, header: str | None) -> bool:
    """Verify a ``v1=<hex>`` signature in constant time."""
    if not secret or header is None:
        return False
    version, separator, provided = header.partition("=")
    if separator != "=" or version != SIGNATURE_VERSION:
        return False
    if len(provided) != _SHA256_HEX_LENGTH or any(
        character not in _HEX_DIGITS for character in provided
    ):
        return False
    expected = hmac.new(secret, body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, provided.lower())


def load_secret(path: Path) -> bytes:
    """Read a single base64 line and require at least 32 decoded bytes."""
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except OSError:
        raise WatchdogSecretError("watchdog secret file could not be read") from None
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if len(lines) != 1:
        raise WatchdogSecretError(
            "watchdog secret file must contain a single base64 line"
        )
    try:
        decoded = base64.b64decode(lines[0], validate=True)
    except binascii.Error, ValueError:
        raise WatchdogSecretError("watchdog secret file is not valid base64") from None
    if len(decoded) < MIN_SECRET_BYTES:
        raise WatchdogSecretError("watchdog secret must decode to at least 32 bytes")
    return decoded


__all__ = [
    "ALERT_SIGNATURE_HEADER",
    "HEARTBEAT_SCHEMA_VERSION",
    "HEARTBEAT_SIGNATURE_HEADER",
    "INSTANCE_ID_PATTERN",
    "MAX_HEARTBEAT_BODY_BYTES",
    "MIN_SECRET_BYTES",
    "Heartbeat",
    "WatchdogSecretError",
    "encode_heartbeat",
    "ensure_utc_datetime",
    "load_secret",
    "require_https_url",
    "sign_body",
    "validate_instance_id",
    "verify_signature",
]
