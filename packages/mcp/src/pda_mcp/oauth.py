"""OAuth2 authorization code + PKCE helpers for MCP HTTP integrations (ADR-030)."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import UUID

import httpx2

from pda_mcp.model import Integration, canonical_resource_uri
from pda_mcp.transports import (
    MAX_MCP_RESPONSE_BYTES,
    TransportTimeout,
    TransportUnavailable,
)
from pda_security.safe_destination import (
    PinnedTransport,
    SafeDestinationValidator,
    UnsafeDestinationError,
)


@dataclass(frozen=True)
class PendingAuthorization:
    owner_id: UUID
    integration_id: UUID
    verifier: str
    redirect_uri: str
    expires_at: float
    issuer: str | None = None
    issuer_required: bool = False


class PendingOAuthStore:
    """Single-use, time-limited pending authorization state."""

    def __init__(self, ttl_seconds: float = 600.0) -> None:
        self._ttl_seconds = ttl_seconds
        self._pending: dict[str, PendingAuthorization] = {}

    def create(
        self,
        owner_id: UUID,
        integration_id: UUID,
        redirect_uri: str,
        *,
        issuer: str | None = None,
        issuer_required: bool = False,
    ) -> tuple[str, str]:
        self._purge()
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        self._pending[state] = PendingAuthorization(
            owner_id=owner_id,
            integration_id=integration_id,
            verifier=verifier,
            redirect_uri=redirect_uri,
            expires_at=time.monotonic() + self._ttl_seconds,
            issuer=issuer,
            issuer_required=issuer_required,
        )
        return state, verifier

    def consume(self, state: str) -> PendingAuthorization | None:
        self._purge()
        return self._pending.pop(state, None)

    def _purge(self) -> None:
        now = time.monotonic()
        expired = [key for key, item in self._pending.items() if item.expires_at <= now]
        for key in expired:
            del self._pending[key]


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def build_authorization_url(
    integration: Integration,
    *,
    redirect_uri: str,
    state: str,
    code_challenge: str,
) -> str:
    if (
        not integration.oauth2_authorization_url
        or not integration.oauth2_token_url
        or not integration.oauth2_client_id
    ):
        raise ValueError("oauth_not_configured")
    parts = urlsplit(integration.oauth2_authorization_url)
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key
        not in {
            "response_type",
            "client_id",
            "redirect_uri",
            "state",
            "code_challenge",
            "code_challenge_method",
            "scope",
            "resource",
        }
    ]
    query.extend(
        [
            ("response_type", "code"),
            ("client_id", integration.oauth2_client_id),
            ("redirect_uri", redirect_uri),
            ("state", state),
            ("code_challenge", code_challenge),
            ("code_challenge_method", "S256"),
        ]
    )
    if integration.oauth2_scope:
        query.append(("scope", integration.oauth2_scope))
    if integration.endpoint:
        query.append(("resource", canonical_resource_uri(integration.endpoint)))
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )


def parse_secret_blob(secret: str | None) -> dict[str, object]:
    if not secret:
        return {}
    try:
        value = json.loads(secret)
    except ValueError:
        return {}
    return dict(value) if isinstance(value, dict) else {}


def serialize_secret_blob(blob: dict[str, object]) -> str:
    return json.dumps(blob, separators=(",", ":"), ensure_ascii=False)


def access_token_from_blob(blob: dict[str, object]) -> str | None:
    token = blob.get("access_token")
    return token if isinstance(token, str) and token else None


def refresh_token_from_blob(blob: dict[str, object]) -> str | None:
    token = blob.get("refresh_token")
    return token if isinstance(token, str) and token else None


def client_secret_from_blob(blob: dict[str, object]) -> str | None:
    value = blob.get("client_secret")
    return value if isinstance(value, str) and value else None


def needs_refresh(blob: dict[str, object]) -> bool:
    if not access_token_from_blob(blob):
        return True
    expires_at = blob.get("expires_at")
    if not isinstance(expires_at, (int, float)):
        return False
    return float(expires_at) <= time.time() + 30.0


def merge_tokens(
    blob: dict[str, object], tokens: dict[str, object]
) -> dict[str, object]:
    merged = dict(blob)
    merged["access_token"] = tokens["access_token"]
    merged["expires_at"] = tokens["expires_at"]
    refresh_token = tokens.get("refresh_token")
    if isinstance(refresh_token, str) and refresh_token:
        merged["refresh_token"] = refresh_token
    return merged


async def _token_request(
    url: str,
    data: dict[str, str],
    *,
    transport: httpx2.AsyncBaseTransport | None,
    timeout: float,
    max_response_bytes: int = MAX_MCP_RESPONSE_BYTES,
    validator: SafeDestinationValidator | None = None,
    allow_private_network: bool = False,
) -> dict[str, object]:
    if max_response_bytes < 1:
        raise ValueError("invalid_response_limit")
    active_validator = validator or SafeDestinationValidator()
    try:
        destination = await active_validator.validate_url(
            url, allow_private_network=allow_private_network
        )
    except UnsafeDestinationError as exc:
        raise TransportUnavailable("endpoint_not_allowed") from exc
    active_transport = transport
    if active_transport is None:
        active_transport = PinnedTransport(
            pinned_ip=destination.pinned_ip,
            host=destination.host,
            port=destination.port,
        )
    try:
        async with (
            httpx2.AsyncClient(
                transport=active_transport,
                timeout=httpx2.Timeout(timeout=timeout),
                follow_redirects=False,
                trust_env=False,
            ) as client,
            client.stream(
                "POST", url, data=data, headers={"Accept": "application/json"}
            ) as response,
        ):
            if response.status_code >= 400:
                raise TransportUnavailable("oauth_token_rejected")
            content = bytearray()
            async for chunk in response.aiter_bytes():
                content.extend(chunk)
                if len(content) > max_response_bytes:
                    raise TransportUnavailable("response_too_large")
            raw = bytes(content)
    except httpx2.TimeoutException as exc:
        raise TransportTimeout("oauth_token_timeout") from exc
    except httpx2.HTTPError as exc:
        raise TransportUnavailable("oauth_token_unavailable") from exc
    try:
        body = json.loads(raw)
    except ValueError as exc:
        raise TransportUnavailable("oauth_token_invalid_response") from exc
    if not isinstance(body, dict):
        raise TransportUnavailable("oauth_token_invalid_response")
    access_token = body.get("access_token")
    if not isinstance(access_token, str) or not access_token:
        raise TransportUnavailable("oauth_token_invalid_response")
    raw_expires = body.get("expires_in", 3600)
    try:
        expires_in = float(raw_expires)
    except TypeError, ValueError:
        expires_in = 3600.0
    refresh_token = body.get("refresh_token")
    return {
        "access_token": access_token,
        "refresh_token": refresh_token if isinstance(refresh_token, str) else None,
        "expires_at": time.time() + max(0.0, expires_in),
    }


async def exchange_authorization_code(
    integration: Integration,
    *,
    code: str,
    redirect_uri: str,
    code_verifier: str,
    client_secret: str | None,
    transport: httpx2.AsyncBaseTransport | None = None,
    timeout: float = 10.0,
    max_response_bytes: int = MAX_MCP_RESPONSE_BYTES,
    validator: SafeDestinationValidator | None = None,
    allow_private_network: bool = False,
) -> dict[str, object]:
    if not integration.oauth2_token_url or not integration.oauth2_client_id:
        raise TransportUnavailable("oauth_not_configured")
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": integration.oauth2_client_id,
        "code_verifier": code_verifier,
    }
    if client_secret:
        data["client_secret"] = client_secret
    if integration.endpoint:
        data["resource"] = canonical_resource_uri(integration.endpoint)
    return await _token_request(
        integration.oauth2_token_url,
        data,
        transport=transport,
        timeout=timeout,
        max_response_bytes=max_response_bytes,
        validator=validator,
        allow_private_network=allow_private_network,
    )


async def refresh_authorization_code_token(
    integration: Integration,
    *,
    refresh_token: str,
    client_secret: str | None,
    transport: httpx2.AsyncBaseTransport | None = None,
    timeout: float = 10.0,
    max_response_bytes: int = MAX_MCP_RESPONSE_BYTES,
    validator: SafeDestinationValidator | None = None,
    allow_private_network: bool = False,
) -> dict[str, object]:
    if not integration.oauth2_token_url or not integration.oauth2_client_id:
        raise TransportUnavailable("oauth_not_configured")
    data = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": integration.oauth2_client_id,
    }
    if client_secret:
        data["client_secret"] = client_secret
    if integration.oauth2_scope:
        data["scope"] = integration.oauth2_scope
    if integration.endpoint:
        data["resource"] = canonical_resource_uri(integration.endpoint)
    return await _token_request(
        integration.oauth2_token_url,
        data,
        transport=transport,
        timeout=timeout,
        max_response_bytes=max_response_bytes,
        validator=validator,
        allow_private_network=allow_private_network,
    )


__all__ = [
    "PendingAuthorization",
    "PendingOAuthStore",
    "access_token_from_blob",
    "build_authorization_url",
    "client_secret_from_blob",
    "exchange_authorization_code",
    "merge_tokens",
    "needs_refresh",
    "parse_secret_blob",
    "pkce_challenge",
    "refresh_authorization_code_token",
    "refresh_token_from_blob",
    "serialize_secret_blob",
]
