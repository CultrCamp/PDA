"""Minimal AWS Signature Version 4 signing for S3-compatible requests."""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from urllib.parse import quote

_ALGORITHM = "AWS4-HMAC-SHA256"
_DEFAULT_SERVICE = "s3"
_TERMINATOR = "aws4_request"
_UNRESERVED = "-_.~"
_SIGNED_HEADER_NAMES = ("host", "x-amz-content-sha256", "x-amz-date")
_SIGNED_HEADERS = ";".join(_SIGNED_HEADER_NAMES)

QueryItems = Mapping[str, str] | Sequence[tuple[str, str]]


def encode_path(path: str) -> str:
    """Single-encode a decoded absolute path with ``/`` kept as separator."""
    if not path.startswith("/"):
        path = f"/{path}"
    return "/".join(quote(segment, safe=_UNRESERVED) for segment in path.split("/"))


def canonical_query_string(query: QueryItems = ()) -> str:
    """Return the sorted, percent-encoded canonical query string."""
    items = query.items() if isinstance(query, Mapping) else query
    encoded = sorted(
        (quote(key, safe=_UNRESERVED), quote(value, safe=_UNRESERVED))
        for key, value in items
    )
    return "&".join(f"{key}={value}" for key, value in encoded)


def _hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret_access_key: str, date: str, region: str, service: str) -> bytes:
    key = _hmac_sha256(f"AWS4{secret_access_key}".encode(), date)
    key = _hmac_sha256(key, region)
    key = _hmac_sha256(key, service)
    return _hmac_sha256(key, _TERMINATOR)


def sign_s3_request(
    *,
    method: str,
    host: str,
    path: str,
    payload_sha256: str,
    region: str,
    access_key_id: str,
    secret_access_key: str,
    query: QueryItems = (),
    now: datetime | None = None,
    service: str = _DEFAULT_SERVICE,
) -> dict[str, str]:
    """Return the SigV4 headers for one S3-compatible request.

    ``path`` is the decoded absolute request path; it is single-encoded with
    ``encode_path`` for both the canonical request and the request URL.
    ``payload_sha256`` is the lowercase hex SHA-256 of the request body.
    """
    timestamp = (now or datetime.now(UTC)).astimezone(UTC)
    amz_date = timestamp.strftime("%Y%m%dT%H%M%SZ")
    date = timestamp.strftime("%Y%m%d")
    scope = f"{date}/{region}/{service}/{_TERMINATOR}"
    canonical_request = (
        f"{method.upper()}\n"
        f"{encode_path(path)}\n"
        f"{canonical_query_string(query)}\n"
        f"host:{host}\n"
        f"x-amz-content-sha256:{payload_sha256}\n"
        f"x-amz-date:{amz_date}\n"
        f"\n"
        f"{_SIGNED_HEADERS}\n"
        f"{payload_sha256}"
    )
    string_to_sign = (
        f"{_ALGORITHM}\n"
        f"{amz_date}\n"
        f"{scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )
    signature = hmac.new(
        _signing_key(secret_access_key, date, region, service),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    authorization = (
        f"{_ALGORITHM} Credential={access_key_id}/{scope}, "
        f"SignedHeaders={_SIGNED_HEADERS}, Signature={signature}"
    )
    return {
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_sha256,
        "Authorization": authorization,
    }
