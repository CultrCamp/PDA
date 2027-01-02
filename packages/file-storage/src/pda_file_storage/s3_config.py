"""S3-compatible FileStorageProvider configuration (ADR-041).

The endpoint is trusted as entered: loopback, private, link-local and plain
HTTP addresses are accepted without any allowlist or ``allow_private_network``
option. Only the URL format is validated. Validation messages are static
strings and never echo input values or secrets.
"""

from __future__ import annotations

import unicodedata
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    PositiveFloat,
    StringConstraints,
    field_validator,
)


def _has_control_character(value: str) -> bool:
    return any(unicodedata.category(char) == "Cc" for char in value)


def _normalize_endpoint(value: str) -> str:
    if _has_control_character(value) or any(char.isspace() for char in value):
        raise ValueError("endpoint must not contain control characters or whitespace")
    if "\\" in value or "?" in value or "#" in value:
        raise ValueError(
            "endpoint must be an http or https URL without query or fragment"
        )
    try:
        parsed = urlsplit(value)
    except ValueError:
        raise ValueError("endpoint must be a valid URL") from None
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("endpoint must use the http or https scheme")
    if (
        "@" in parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("endpoint must not include user information")
    hostname = parsed.hostname
    if not hostname:
        raise ValueError("endpoint must include a host")
    try:
        port = parsed.port
    except ValueError:
        raise ValueError("endpoint must include a valid port") from None
    if port is not None and not 1 <= port <= 65535:
        raise ValueError("endpoint must include a valid port")
    if parsed.path not in ("", "/"):
        raise ValueError("endpoint must not include a path")
    host = f"[{hostname}]" if ":" in hostname else hostname
    netloc = f"{host}:{port}" if port is not None else host
    return f"{scheme}://{netloc}"


def _validate_region(value: str) -> str:
    if not value or not all(
        char.isascii() and (char.isalnum() or char == "-") for char in value
    ):
        raise ValueError("region must contain only ASCII letters, digits, and hyphens")
    return value


def _validate_bucket(value: str) -> str:
    if _has_control_character(value) or any(char.isspace() for char in value):
        raise ValueError("bucket must not contain control characters or whitespace")
    if "/" in value or "\\" in value:
        raise ValueError("bucket must not contain path separators")
    if value in (".", ".."):
        raise ValueError("bucket must be a valid bucket name")
    return value


def _validate_prefix(value: str) -> str:
    if _has_control_character(value) or "\\" in value:
        raise ValueError("prefix must not contain control characters or backslashes")
    trimmed = value.strip("/")
    if trimmed:
        for segment in trimmed.split("/"):
            if not segment or segment in (".", ".."):
                raise ValueError("prefix must contain only non-empty path segments")
    return trimmed


def _reject_control_characters(value: str) -> str:
    if _has_control_character(value):
        raise ValueError("value must not contain control characters")
    return value


class S3CompatibleConfig(BaseModel):
    """Configuration of the S3-compatible FileStorageProvider."""

    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
    )

    adapter_type: Literal["s3_compatible"] = "s3_compatible"
    endpoint: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=512),
    ]
    region: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=64),
    ] = "us-east-1"
    bucket: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=255),
    ]
    prefix: Annotated[
        str,
        StringConstraints(strip_whitespace=True, max_length=512),
    ] = "pda"
    access_key_id: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=256),
    ]
    secret_access_key: Annotated[
        str,
        StringConstraints(min_length=1, max_length=256),
    ]
    path_style: bool = False
    timeout_seconds: PositiveFloat = 30.0
    connect_timeout_seconds: PositiveFloat = 5.0

    @field_validator("endpoint")
    @classmethod
    def _normalize_endpoint(cls, value: str) -> str:
        return _normalize_endpoint(value)

    @field_validator("region")
    @classmethod
    def _validate_region(cls, value: str) -> str:
        return _validate_region(value)

    @field_validator("bucket")
    @classmethod
    def _validate_bucket(cls, value: str) -> str:
        return _validate_bucket(value)

    @field_validator("prefix")
    @classmethod
    def _validate_prefix(cls, value: str) -> str:
        return _validate_prefix(value)

    @field_validator("access_key_id", "secret_access_key")
    @classmethod
    def _reject_control_characters(cls, value: str) -> str:
        return _reject_control_characters(value)
