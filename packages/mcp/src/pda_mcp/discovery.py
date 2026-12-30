"""OAuth discovery and dynamic client registration for MCP HTTP integrations."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx2

from pda_mcp.model import OAuth2Flow, canonical_resource_uri
from pda_mcp.transports import MAX_MCP_RESPONSE_BYTES
from pda_security.safe_destination import (
    PinnedTransport,
    SafeDestinationValidator,
    UnsafeDestinationError,
)

_DISCOVERY_ERROR = "oauth_discovery_failed"
_REGISTRATION_ERROR = "oauth_registration_failed"
_BEARER_CHALLENGE = re.compile(r"(?i)\bBearer\b")
_AUTH_PARAM = re.compile(r'([A-Za-z0-9_-]+)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,]+))')


class OAuthDiscoveryError(RuntimeError):
    """OAuth metadata discovery or client registration failed."""

    def __init__(self, code: str = _DISCOVERY_ERROR) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class OAuthDiscovery:
    issuer: str
    token_url: str
    authorization_url: str | None
    scope: str | None
    flow: OAuth2Flow
    registration_endpoint: str | None
    authorization_response_iss_parameter_supported: bool
    client_id_metadata_document_supported: bool


@dataclass(frozen=True)
class _Challenge:
    resource_metadata: str | None = None
    scope: str | None = None


@dataclass(frozen=True)
class _ProtectedResource:
    authorization_servers: tuple[str, ...]
    scopes_supported: tuple[str, ...]
    scope: str | None


@dataclass(frozen=True)
class _AuthorizationServer:
    issuer: str
    token_endpoint: str
    authorization_endpoint: str | None
    registration_endpoint: str | None
    grant_types_supported: tuple[str, ...] | None
    authorization_response_iss_parameter_supported: bool
    client_id_metadata_document_supported: bool


def _is_https_url(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        parts = urlsplit(value.strip())
        port = parts.port
    except ValueError:
        return False
    if port is not None and not 1 <= port <= 65535:
        return False
    return (
        parts.scheme.lower() == "https"
        and bool(parts.hostname)
        and parts.username is None
        and parts.password is None
    )


def is_client_id_metadata_url(value: object) -> bool:
    """Return whether value is an HTTPS URL with a path component for CIMD."""
    if not _is_https_url(value):
        return False
    assert isinstance(value, str)
    parts = urlsplit(value.strip())
    return bool(parts.path and parts.path != "/")


def _string_tuple(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return None
    return tuple(item.strip() for item in value if item.strip())


def _parse_challenge(headers: list[str]) -> _Challenge:
    for header in headers:
        for match in _BEARER_CHALLENGE.finditer(header):
            params: dict[str, str] = {}
            for param in _AUTH_PARAM.finditer(header[match.end() :]):
                raw = param.group(2) if param.group(2) is not None else param.group(3)
                if raw is None:
                    continue
                value = raw.replace('\\"', '"').replace("\\\\", "\\")
                params[param.group(1).lower()] = value
            resource_metadata = params.get("resource_metadata")
            scope = params.get("scope")
            if resource_metadata or scope:
                return _Challenge(resource_metadata=resource_metadata, scope=scope)
    return _Challenge()


def _protected_resource_urls(endpoint: str) -> list[str]:
    parts = urlsplit(endpoint)
    origin = f"{parts.scheme.lower()}://{parts.netloc}"
    path = parts.path.rstrip("/")
    urls: list[str] = []
    if path:
        urls.append(f"{origin}/.well-known/oauth-protected-resource{path}")
    urls.append(f"{origin}/.well-known/oauth-protected-resource")
    return urls


def _authorization_server_urls(issuer: str) -> list[str]:
    parts = urlsplit(issuer)
    origin = f"{parts.scheme.lower()}://{parts.netloc}"
    path = parts.path.rstrip("/")
    if path:
        return [
            f"{origin}/.well-known/oauth-authorization-server{path}",
            f"{origin}/.well-known/openid-configuration{path}",
            f"{origin}{path}/.well-known/openid-configuration",
        ]
    return [
        f"{origin}/.well-known/oauth-authorization-server",
        f"{origin}/.well-known/openid-configuration",
    ]


async def _request(
    method: str,
    url: str,
    *,
    transport: httpx2.AsyncBaseTransport | None,
    timeout: float,
    max_response_bytes: int,
    validator: SafeDestinationValidator,
    allow_private_network: bool,
    json_body: dict[str, object] | None = None,
    error_code: str = _DISCOVERY_ERROR,
) -> tuple[int, list[str], bytes]:
    if max_response_bytes < 1:
        raise ValueError("invalid_response_limit")
    try:
        destination = await validator.validate_url(
            url, allow_private_network=allow_private_network
        )
    except UnsafeDestinationError as exc:
        raise OAuthDiscoveryError(error_code) from exc
    active_transport = transport
    if active_transport is None:
        active_transport = PinnedTransport(
            pinned_ip=destination.pinned_ip,
            addresses=destination.addresses,
            host=destination.host,
            port=destination.port,
        )
    headers = {"Accept": "application/json"}
    try:
        async with httpx2.AsyncClient(
            transport=active_transport,
            timeout=httpx2.Timeout(timeout=timeout),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            if json_body is None:
                request = client.stream(method, url, headers=headers)
            else:
                request = client.stream(method, url, headers=headers, json=json_body)
            async with request as response:
                content = bytearray()
                async for chunk in response.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > max_response_bytes:
                        raise OAuthDiscoveryError(error_code)
                return (
                    response.status_code,
                    response.headers.get_list("www-authenticate"),
                    bytes(content),
                )
    except httpx2.TimeoutException as exc:
        raise OAuthDiscoveryError(error_code) from exc
    except httpx2.HTTPError as exc:
        raise OAuthDiscoveryError(error_code) from exc


async def _fetch_json(
    url: str,
    *,
    transport: httpx2.AsyncBaseTransport | None,
    timeout: float,
    max_response_bytes: int,
    validator: SafeDestinationValidator,
    allow_private_network: bool,
) -> dict[str, object] | None:
    try:
        status, _, content = await _request(
            "GET",
            url,
            transport=transport,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            validator=validator,
            allow_private_network=allow_private_network,
        )
    except OAuthDiscoveryError:
        return None
    if status != 200:
        return None
    try:
        body = json.loads(content)
    except ValueError:
        return None
    return body if isinstance(body, dict) else None


async def _probe_challenge(
    endpoint: str,
    *,
    transport: httpx2.AsyncBaseTransport | None,
    timeout: float,
    max_response_bytes: int,
    validator: SafeDestinationValidator,
    allow_private_network: bool,
) -> _Challenge:
    try:
        status, auth_headers, _ = await _request(
            "POST",
            endpoint,
            transport=transport,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            validator=validator,
            allow_private_network=allow_private_network,
            json_body={"method": "tools/list"},
        )
    except OAuthDiscoveryError:
        return _Challenge()
    if status == 401:
        return _parse_challenge(auth_headers)
    return _Challenge()


async def _discover_protected_resource(
    endpoint: str,
    *,
    challenge: _Challenge,
    transport: httpx2.AsyncBaseTransport | None,
    timeout: float,
    max_response_bytes: int,
    validator: SafeDestinationValidator,
    allow_private_network: bool,
) -> _ProtectedResource:
    candidates: list[str] = []
    if challenge.resource_metadata:
        candidates.append(challenge.resource_metadata)
    candidates.extend(_protected_resource_urls(endpoint))
    expected_resource = canonical_resource_uri(endpoint)
    seen: set[str] = set()
    for url in candidates:
        if url in seen or not _is_https_url(url):
            continue
        seen.add(url)
        document = await _fetch_json(
            url,
            transport=transport,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            validator=validator,
            allow_private_network=allow_private_network,
        )
        if document is None:
            continue
        resource = document.get("resource")
        if (
            not isinstance(resource, str)
            or canonical_resource_uri(resource) != expected_resource
        ):
            continue
        servers_raw = document.get("authorization_servers")
        if not isinstance(servers_raw, list):
            continue
        servers = tuple(
            server.strip()
            for server in servers_raw
            if isinstance(server, str) and _is_https_url(server)
        )
        if not servers:
            continue
        scopes_supported = _string_tuple(document.get("scopes_supported")) or ()
        challenge_scope = (challenge.scope or "").strip()
        scope = challenge_scope or " ".join(scopes_supported) or None
        return _ProtectedResource(
            authorization_servers=servers,
            scopes_supported=scopes_supported,
            scope=scope,
        )
    raise OAuthDiscoveryError(_DISCOVERY_ERROR)


async def _discover_authorization_server(
    issuers: tuple[str, ...],
    *,
    flow: OAuth2Flow,
    transport: httpx2.AsyncBaseTransport | None,
    timeout: float,
    max_response_bytes: int,
    validator: SafeDestinationValidator,
    allow_private_network: bool,
) -> tuple[_AuthorizationServer, OAuth2Flow]:
    for issuer in issuers:
        if not _is_https_url(issuer):
            continue
        document: dict[str, object] | None = None
        for url in _authorization_server_urls(issuer):
            document = await _fetch_json(
                url,
                transport=transport,
                timeout=timeout,
                max_response_bytes=max_response_bytes,
                validator=validator,
                allow_private_network=allow_private_network,
            )
            if document is not None:
                break
        if document is None or document.get("issuer") != issuer:
            continue
        token_endpoint = document.get("token_endpoint")
        if not isinstance(token_endpoint, str) or not _is_https_url(token_endpoint):
            continue
        raw_authorization_endpoint = document.get("authorization_endpoint")
        if raw_authorization_endpoint is not None and not _is_https_url(
            raw_authorization_endpoint
        ):
            continue
        authorization_endpoint = (
            raw_authorization_endpoint
            if isinstance(raw_authorization_endpoint, str)
            else None
        )
        raw_registration_endpoint = document.get("registration_endpoint")
        if raw_registration_endpoint is not None and not _is_https_url(
            raw_registration_endpoint
        ):
            continue
        registration_endpoint = (
            raw_registration_endpoint
            if isinstance(raw_registration_endpoint, str)
            else None
        )
        grant_types = _string_tuple(document.get("grant_types_supported"))
        effective_flow = flow
        if (
            flow is OAuth2Flow.CLIENT_CREDENTIALS
            and grant_types is not None
            and "client_credentials" not in grant_types
            and "authorization_code" in grant_types
        ):
            effective_flow = OAuth2Flow.AUTHORIZATION_CODE
        if (
            effective_flow is OAuth2Flow.AUTHORIZATION_CODE
            and authorization_endpoint is None
        ):
            continue
        return (
            _AuthorizationServer(
                issuer=issuer,
                token_endpoint=token_endpoint,
                authorization_endpoint=authorization_endpoint,
                registration_endpoint=registration_endpoint,
                grant_types_supported=grant_types,
                authorization_response_iss_parameter_supported=document.get(
                    "authorization_response_iss_parameter_supported"
                )
                is True,
                client_id_metadata_document_supported=document.get(
                    "client_id_metadata_document_supported"
                )
                is True,
            ),
            effective_flow,
        )
    raise OAuthDiscoveryError(_DISCOVERY_ERROR)


async def discover_oauth(
    endpoint: str,
    *,
    flow: OAuth2Flow,
    transport: httpx2.AsyncBaseTransport | None = None,
    timeout: float = 10.0,
    max_response_bytes: int = MAX_MCP_RESPONSE_BYTES,
    validator: SafeDestinationValidator | None = None,
    allow_private_network: bool = False,
) -> OAuthDiscovery:
    """Discover OAuth endpoints and scope from the MCP server's metadata."""
    active_validator = validator or SafeDestinationValidator()
    challenge = await _probe_challenge(
        endpoint,
        transport=transport,
        timeout=timeout,
        max_response_bytes=max_response_bytes,
        validator=active_validator,
        allow_private_network=allow_private_network,
    )
    protected = await _discover_protected_resource(
        endpoint,
        challenge=challenge,
        transport=transport,
        timeout=timeout,
        max_response_bytes=max_response_bytes,
        validator=active_validator,
        allow_private_network=allow_private_network,
    )
    server, effective_flow = await _discover_authorization_server(
        protected.authorization_servers,
        flow=flow,
        transport=transport,
        timeout=timeout,
        max_response_bytes=max_response_bytes,
        validator=active_validator,
        allow_private_network=allow_private_network,
    )
    return OAuthDiscovery(
        issuer=server.issuer,
        token_url=server.token_endpoint,
        authorization_url=(
            server.authorization_endpoint
            if effective_flow is OAuth2Flow.AUTHORIZATION_CODE
            else None
        ),
        scope=protected.scope,
        flow=effective_flow,
        registration_endpoint=server.registration_endpoint,
        authorization_response_iss_parameter_supported=server.authorization_response_iss_parameter_supported,
        client_id_metadata_document_supported=server.client_id_metadata_document_supported,
    )


def _application_type(redirect_uri: str) -> str:
    host = (urlsplit(redirect_uri).hostname or "").lower()
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".localhost"):
        return "native"
    return "web"


async def register_oauth_client(
    registration_endpoint: str | None,
    *,
    flow: OAuth2Flow,
    scope: str | None,
    redirect_uri: str | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    timeout: float = 10.0,
    max_response_bytes: int = MAX_MCP_RESPONSE_BYTES,
    validator: SafeDestinationValidator | None = None,
    allow_private_network: bool = False,
) -> tuple[str, str | None]:
    """Register a client dynamically and return (client_id, client_secret)."""
    if not _is_https_url(registration_endpoint):
        raise OAuthDiscoveryError(_REGISTRATION_ERROR)
    assert isinstance(registration_endpoint, str)
    payload: dict[str, object] = {"client_name": "PDA"}
    if flow is OAuth2Flow.AUTHORIZATION_CODE:
        if not redirect_uri:
            raise OAuthDiscoveryError(_REGISTRATION_ERROR)
        payload.update(
            {
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
                "application_type": _application_type(redirect_uri),
            }
        )
    else:
        payload.update(
            {
                "grant_types": ["client_credentials"],
                "token_endpoint_auth_method": "client_secret_post",
            }
        )
    if scope:
        payload["scope"] = scope
    active_validator = validator or SafeDestinationValidator()
    status, _, content = await _request(
        "POST",
        registration_endpoint,
        transport=transport,
        timeout=timeout,
        max_response_bytes=max_response_bytes,
        validator=active_validator,
        allow_private_network=allow_private_network,
        json_body=payload,
        error_code=_REGISTRATION_ERROR,
    )
    if status not in {200, 201}:
        raise OAuthDiscoveryError(_REGISTRATION_ERROR)
    try:
        body = json.loads(content)
    except ValueError as exc:
        raise OAuthDiscoveryError(_REGISTRATION_ERROR) from exc
    if not isinstance(body, dict):
        raise OAuthDiscoveryError(_REGISTRATION_ERROR)
    client_id = body.get("client_id")
    if not isinstance(client_id, str) or not client_id.strip():
        raise OAuthDiscoveryError(_REGISTRATION_ERROR)
    raw_secret = body.get("client_secret")
    client_secret = (
        raw_secret.strip()
        if isinstance(raw_secret, str) and raw_secret.strip()
        else None
    )
    return client_id.strip(), client_secret


__all__ = [
    "OAuthDiscovery",
    "OAuthDiscoveryError",
    "discover_oauth",
    "is_client_id_metadata_url",
    "register_oauth_client",
]
