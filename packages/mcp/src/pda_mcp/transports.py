"""MCP transport adapters: STDIO and Streamable HTTP (ADR-006, ADR-016, FR-11).

Transports are thin, stateless clients. Allowlist enforcement happens in the
manager before a transport is constructed; timeouts and concurrency limits are
enforced here so every call path shares the same bounds.

The HTTP transport implements the MCP 2026-07-28 Streamable HTTP standard with
a dual-era fallback to the legacy ``initialize`` handshake. STDIO is provided
by :mod:`pda_mcp.stdio` and re-exported here for existing callers.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import logging
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx2

import pda_mcp.stdio as _stdio_module
from pda_mcp.model import (
    Integration,
    IntegrationKind,
    MCPServerAuthType,
    OAuth2Flow,
    canonical_resource_uri,
)
from pda_mcp.protocol import (
    JSONRPC_METHOD_NOT_FOUND,
    LEGACY_PROTOCOL_VERSIONS,
    MAX_MCP_RESPONSE_BYTES,
    MAX_PROMPTS_COUNT,
    MAX_PROMPTS_LIST_PAGES,
    MAX_RESOURCE_TEMPLATES_COUNT,
    MAX_RESOURCES_COUNT,
    MAX_TOOLS_COUNT,
    MAX_TOOLS_LIST_PAGES,
    MCP_HEADER_MISMATCH,
    MCP_METHOD_HEADER,
    MCP_NAME_HEADER,
    MCP_PROTOCOL_VERSION_HEADER,
    MCP_SESSION_ID_HEADER,
    MCP_UNSUPPORTED_PROTOCOL_VERSION,
    PROTOCOL_VERSION_DEPRECATED_SSE,
    PROTOCOL_VERSION_LATEST,
    PROTOCOL_VERSION_LEGACY,
    RECOGNIZED_LATEST_ERRORS,
    HeaderSchemaError,
    JsonRpcFailure,
    JsonRpcResponse,
    MCPInputRequired,
    MCPPromptResult,
    MCPResourceResult,
    MCPToolCallOutcome,
    ResponseCache,
    SSEParser,
    TransportTimeout,
    TransportUnavailable,
    encode_mcp_name,
    extract_header_annotations,
    jsonrpc_error_code_to_transport_code,
    latest_meta,
    legacy_initialize_params,
    mirror_param_headers,
    notification_envelope,
    parse_call_tool_result,
    parse_get_prompt_result,
    parse_jsonrpc_response,
    parse_read_resource_result,
    request_envelope,
    strict_json_loads,
    try_parse_jsonrpc_error_any_id,
    validate_result_type,
)
from pda_mcp.stdio import (
    StdioTransport,
    reset_stdio_processes,
    validate_cwd_registration,
    validate_cwd_runtime,
)
from pda_mcp.stdio import (
    close_integration_transport as _close_stdio_integration_transport,
)
from pda_security.safe_destination import (
    PinnedTransport,
    SafeDestinationValidator,
    UnsafeDestinationError,
    ValidatedDestination,
)

logger = logging.getLogger(__name__)

# Compatibility seam: existing tests patch ``pda_mcp.transports.subprocess.Popen``
# while the STDIO implementation lives in :mod:`pda_mcp.stdio`.
subprocess = _stdio_module.subprocess

_LEGACY_METHOD_NOT_FOUND = -32000
_WIDGET_UNSUPPORTED_CODES = frozenset(
    {JSONRPC_METHOD_NOT_FOUND, _LEGACY_METHOD_NOT_FOUND}
)
_MRTR_NAME_METHODS = frozenset({"tools/call", "prompts/get"})
_BARE_ERA_RECOVERY_STATUSES = frozenset({400, 404, 405})

_OAUTH2_TOKEN_CACHE: dict[tuple[str, str, str, str, str], tuple[str, float]] = {}
_HTTP_RESPONSE_CACHE = ResponseCache()
_ERA_CACHE: dict[tuple[tuple[str, str, int], str, str], _EraState] = {}
_ID_COUNTER = itertools.count(1)


@dataclass
class _EraState:
    era: Literal["latest", "legacy"]
    version: str
    session_id: str | None = None


@dataclass(frozen=True)
class _HttpOutcome:
    status: int
    headers: Mapping[str, str]
    response: JsonRpcResponse | None = None
    failure: JsonRpcFailure | None = None
    body: bytes = b""


class _InvalidDiscoverResult(Exception):
    """Internal marker for a malformed ``server/discover`` result."""


async def _read_bounded(
    response: httpx2.Response, max_response_bytes: int
) -> bytes:
    body = bytearray()
    async for chunk in response.aiter_bytes():
        body.extend(chunk)
        if len(body) > max_response_bytes:
            raise TransportUnavailable("response_too_large")
    return bytes(body)


def _with_query_param(endpoint: str, name: str, value: str) -> str:
    parts = urlsplit(endpoint)
    query = [
        (key, item)
        for key, item in parse_qsl(parts.query, keep_blank_values=True)
        if key != name
    ]
    query.append((name, value))
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)
    )


async def validate_mcp_destination(
    validator: SafeDestinationValidator, url: str
) -> ValidatedDestination:
    """Validate an MCP HTTPS URL, trusting owner-entered private/loopback hosts.

    MCP HTTP endpoints and OAuth2 token URLs are owner-entered (ADR-043), so
    private, loopback, and CGNAT destinations are allowed without
    ``allow_private_network``. HTTPS remains required, and metadata, link-local,
    unspecified, multicast, reserved, and Teredo destinations stay blocked.
    """
    parts = urlsplit(url)
    if parts.scheme.lower() != "https" or not parts.hostname:
        raise TransportUnavailable("endpoint_not_allowed")
    try:
        return await validator.validate_url(url, allow_private_network=True)
    except UnsafeDestinationError as exc:
        raise TransportUnavailable("endpoint_not_allowed") from exc


class MCPTransport(Protocol):
    async def list_tools(self) -> list[dict[str, object]]: ...

    async def list_widgets(self) -> list[dict[str, object]]: ...

    async def list_prompts(self) -> list[dict[str, object]]: ...

    async def list_resources(self) -> list[dict[str, object]]: ...

    async def list_resource_templates(self) -> list[dict[str, object]]: ...

    async def get_prompt(
        self, name: str, arguments: Mapping[str, str]
    ) -> MCPPromptResult: ...

    async def read_resource(self, uri: str) -> MCPResourceResult: ...

    async def call_tool(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, Any] | MCPToolCallOutcome: ...


class MockMCPTransport:
    """Isolated in-process transport for tests; never performs I/O."""

    def __init__(
        self,
        *,
        tools: list[dict[str, object]] | None = None,
        widgets: list[dict[str, object]] | None = None,
        prompts: list[dict[str, object]] | None = None,
        resources: list[dict[str, object]] | None = None,
        resource_templates: list[dict[str, object]] | None = None,
        prompt_results: dict[str, dict[str, object]] | None = None,
        resource_results: dict[str, dict[str, object]] | None = None,
        results: dict[str, dict[str, object]] | None = None,
    ) -> None:
        self._tools = list(tools or [])
        self._widgets = list(widgets or [])
        self._prompts = list(prompts or [])
        self._resources = list(resources or [])
        self._resource_templates = list(resource_templates or [])
        self._prompt_results = dict(prompt_results or {})
        self._resource_results = dict(resource_results or {})
        self._results = dict(results or {})

    async def list_tools(self) -> list[dict[str, object]]:
        tools: list[dict[str, object]] = []
        for item in self._tools:
            tool = dict(item)
            tool.setdefault("inputSchema", {"type": "object"})
            tools.append(tool)
        return tools

    async def list_widgets(self) -> list[dict[str, object]]:
        return list(self._widgets)

    async def list_prompts(self) -> list[dict[str, object]]:
        return list(self._prompts)

    async def list_resources(self) -> list[dict[str, object]]:
        return list(self._resources)

    async def list_resource_templates(self) -> list[dict[str, object]]:
        return list(self._resource_templates)

    async def get_prompt(
        self, name: str, arguments: Mapping[str, str]
    ) -> MCPPromptResult:
        del arguments
        if name not in self._prompt_results:
            raise TransportUnavailable("prompt_unavailable")
        return parse_get_prompt_result(self._prompt_results[name])

    async def read_resource(self, uri: str) -> MCPResourceResult:
        if uri not in self._resource_results:
            raise TransportUnavailable("resource_unavailable")
        return parse_read_resource_result(self._resource_results[uri])

    async def call_tool(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, object]:
        del arguments
        if name not in self._results:
            raise TransportUnavailable("tool_unavailable")
        return dict(self._results[name])


def _origin_key(endpoint: str) -> tuple[str, str, int]:
    parts = urlsplit(endpoint)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, port)


def _header_value(headers: Mapping[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return None


def _content_type(headers: Mapping[str, str]) -> str:
    raw = _header_value(headers, "content-type") or ""
    return raw.split(";", 1)[0].strip().lower()


def _supported_versions(failure: JsonRpcFailure) -> list[str]:
    data = failure.data
    if not isinstance(data, Mapping):
        return []
    supported = data.get("supported")
    if not isinstance(supported, list):
        return []
    return [item for item in supported if isinstance(item, str)]


def _outcome_failure(outcome: _HttpOutcome) -> JsonRpcFailure | None:
    if outcome.response is not None and outcome.response.failure is not None:
        return outcome.response.failure
    return outcome.failure


def _outcome_error(outcome: _HttpOutcome) -> TransportUnavailable:
    failure = _outcome_failure(outcome)
    if failure is not None:
        code = failure.code
        return TransportUnavailable(
            jsonrpc_error_code_to_transport_code(code),
            http_status=outcome.status,
            jsonrpc_code=code,
        )
    if outcome.status >= 400:
        return TransportUnavailable("transport_error", http_status=outcome.status)
    return TransportUnavailable(
        "transport_invalid_response", http_status=outcome.status
    )


def _serialized_size(value: object) -> int:
    try:
        return len(
            json.dumps(
                value,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        )
    except (TypeError, ValueError) as exc:
        raise TransportUnavailable("transport_invalid_response") from exc


def _encode_payload(envelope: Mapping[str, object]) -> bytes:
    try:
        return json.dumps(
            envelope,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise TransportUnavailable("invalid_arguments") from exc


def _discover_outcome(
    result: Mapping[str, object],
) -> Literal["latest", "legacy"]:
    try:
        validate_result_type(result, method="server/discover")
    except TransportUnavailable as exc:
        raise _InvalidDiscoverResult from exc
    supported = result.get("supportedVersions")
    capabilities = result.get("capabilities")
    if not isinstance(supported, list) or not all(
        isinstance(version, str) for version in supported
    ):
        raise _InvalidDiscoverResult
    if not isinstance(capabilities, Mapping):
        raise _InvalidDiscoverResult
    if PROTOCOL_VERSION_LATEST in supported:
        return "latest"
    if any(version in LEGACY_PROTOCOL_VERSIONS for version in supported):
        return "legacy"
    raise TransportUnavailable("unsupported_protocol_version")


def _response_id_matches(raw: Mapping[str, object], expected_id: int) -> bool:
    if "id" not in raw:
        return False
    response_id = raw["id"]
    return (
        not isinstance(response_id, bool)
        and type(response_id) is type(expected_id)
        and response_id == expected_id
    )


def reset_transport_caches() -> None:
    """Clear process-memory transport caches and close STDIO processes."""
    _ERA_CACHE.clear()
    _HTTP_RESPONSE_CACHE.clear()
    _OAUTH2_TOKEN_CACHE.clear()
    reset_stdio_processes()


class StreamableHttpTransport:
    """Streamable HTTP MCP client. TLS and allowlist are checked by the manager."""

    supports_tool_schema = True
    supports_list_tools_bypass = True

    def __init__(
        self,
        integration: Integration,
        *,
        secret: str | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        validator: SafeDestinationValidator | None = None,
        timeout: float = 10.0,
        max_concurrency: int = 4,
        max_response_bytes: int = MAX_MCP_RESPONSE_BYTES,
    ) -> None:
        if integration.kind is not IntegrationKind.MCP_HTTP:
            raise ValueError("http_transport_requires_http_integration")
        if not integration.endpoint:
            raise ValueError("endpoint_required")
        if max_concurrency < 1:
            raise ValueError("invalid_concurrency")
        if max_response_bytes < 1:
            raise ValueError("invalid_response_limit")
        self.endpoint = integration.endpoint
        self._secret = secret
        self._auth_type = integration.auth_type
        self._auth_header = integration.auth_header
        self._auth_query_param = integration.auth_query_param
        self._oauth2_flow = integration.oauth2_flow
        self._oauth2_token_url = integration.oauth2_token_url
        self._oauth2_client_id = integration.oauth2_client_id
        self._oauth2_scope = integration.oauth2_scope
        self._transport = transport
        self._validator = validator or SafeDestinationValidator()
        self._timeout = timeout
        self._max_response_bytes = max_response_bytes
        self._semaphore = asyncio.Semaphore(max_concurrency)

    async def _validated_destination(self, url: str) -> ValidatedDestination:
        return await validate_mcp_destination(self._validator, url)

    def _http_transport(
        self, destination: ValidatedDestination
    ) -> httpx2.AsyncBaseTransport:
        if self._transport is not None:
            return self._transport
        return PinnedTransport(
            pinned_ip=destination.pinned_ip,
            addresses=destination.addresses,
            host=destination.host,
            port=destination.port,
        )

    def _oauth2_cache_key(self) -> tuple[str, str, str, str, str]:
        secret_hash = hashlib.sha256((self._secret or "").encode()).hexdigest()
        return (
            self._oauth2_token_url or "",
            self._oauth2_client_id or "",
            self._oauth2_scope or "",
            secret_hash,
            self.endpoint,
        )

    def _clear_oauth2_cache(self) -> None:
        _OAUTH2_TOKEN_CACHE.pop(self._oauth2_cache_key(), None)

    def _auth_context_key(self) -> str:
        material = json.dumps(
            {
                "auth_type": self._auth_type.value,
                "auth_header": self._auth_header,
                "auth_query_param": self._auth_query_param,
                "oauth2_flow": self._oauth2_flow.value,
                "oauth2_token_url": self._oauth2_token_url,
                "oauth2_client_id": self._oauth2_client_id,
                "oauth2_scope": self._oauth2_scope,
                "secret": self._secret or "",
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def _era_cache_key(self) -> tuple[tuple[str, str, int], str, str]:
        return (
            _origin_key(self.endpoint),
            self.endpoint,
            self._auth_context_key(),
        )

    def _oauth_retry_eligible(self) -> bool:
        return (
            self._auth_type is MCPServerAuthType.OAUTH2
            and self._oauth2_flow is OAuth2Flow.CLIENT_CREDENTIALS
        )

    async def _oauth2_access_token(self) -> str:
        if self._oauth2_flow is OAuth2Flow.AUTHORIZATION_CODE:
            try:
                blob = json.loads(self._secret or "")
            except ValueError:
                blob = {}
            token = blob.get("access_token") if isinstance(blob, dict) else None
            if not isinstance(token, str) or not token:
                raise TransportUnavailable("oauth_not_authorized")
            return token
        token_url = self._oauth2_token_url
        if not token_url or not self._oauth2_client_id:
            raise TransportUnavailable("oauth2_config_invalid")
        cache_key = self._oauth2_cache_key()
        cached = _OAUTH2_TOKEN_CACHE.get(cache_key)
        if cached is not None and cached[1] > time.monotonic():
            return cached[0]
        destination = await self._validated_destination(token_url)
        transport = self._http_transport(destination)
        data = {
            "grant_type": "client_credentials",
            "client_id": self._oauth2_client_id,
        }
        if self._secret:
            data["client_secret"] = self._secret
        if self._oauth2_scope:
            data["scope"] = self._oauth2_scope
        data["resource"] = canonical_resource_uri(self.endpoint)
        try:
            async with (
                httpx2.AsyncClient(
                    transport=transport,
                    timeout=httpx2.Timeout(timeout=self._timeout),
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
                client.stream(
                    "POST",
                    token_url,
                    data=data,
                    headers={"Accept": "application/json"},
                ) as response,
            ):
                if response.status_code >= 400:
                    raise TransportUnavailable("oauth_token_rejected")
                content = await _read_bounded(response, self._max_response_bytes)
        except httpx2.TimeoutException as exc:
            raise TransportTimeout("oauth_token_timeout") from exc
        except httpx2.HTTPError as exc:
            raise TransportUnavailable("oauth_token_unavailable") from exc
        try:
            body = json.loads(content)
        except ValueError as exc:
            raise TransportUnavailable("oauth_token_invalid_response") from exc
        token = body.get("access_token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token:
            raise TransportUnavailable("oauth_token_invalid_response")
        raw_expires = body.get("expires_in", 3600)
        try:
            expires_in = float(raw_expires)
        except TypeError, ValueError:
            expires_in = 3600.0
        ttl = max(0.0, expires_in - 30.0)
        _OAUTH2_TOKEN_CACHE[cache_key] = (token, time.monotonic() + ttl)
        return token

    async def _request_target(self) -> tuple[str, dict[str, str]]:
        headers: dict[str, str] = {}
        if self._auth_type is MCPServerAuthType.NONE:
            return self.endpoint, headers
        if self._auth_type is MCPServerAuthType.OAUTH2:
            headers["Authorization"] = (
                f"Bearer {await self._oauth2_access_token()}"
            )
            return self.endpoint, headers
        if not self._secret:
            raise TransportUnavailable("secret_missing")
        if self._auth_type is MCPServerAuthType.BEARER:
            headers["Authorization"] = f"Bearer {self._secret}"
        elif self._auth_type is MCPServerAuthType.HEADER:
            if not self._auth_header:
                raise TransportUnavailable("auth_header_required")
            headers[self._auth_header] = self._secret
        elif self._auth_type is MCPServerAuthType.QUERY:
            if not self._auth_query_param:
                raise TransportUnavailable("auth_query_param_required")
            url = _with_query_param(
                self.endpoint, self._auth_query_param, self._secret
            )
            return url, headers
        return self.endpoint, headers

    def _base_headers(
        self,
        era_state: _EraState,
        *,
        method: str | None,
        include_protocol: bool = True,
    ) -> dict[str, str]:
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if include_protocol:
            headers[MCP_PROTOCOL_VERSION_HEADER] = era_state.version
            if era_state.era == "latest":
                if method is not None:
                    headers[MCP_METHOD_HEADER] = method
            elif era_state.session_id:
                headers[MCP_SESSION_ID_HEADER] = era_state.session_id
        return headers

    async def _post_envelope(
        self,
        url: str,
        headers: Mapping[str, str],
        envelope: Mapping[str, object],
        *,
        expected_id: int | None,
    ) -> _HttpOutcome:
        payload = _encode_payload(envelope)
        destination = await self._validated_destination(self.endpoint)
        transport = self._http_transport(destination)
        try:
            async with asyncio.timeout(self._timeout):
                async with (
                    httpx2.AsyncClient(
                        transport=transport,
                        timeout=httpx2.Timeout(timeout=self._timeout),
                        follow_redirects=False,
                        trust_env=False,
                    ) as client,
                    client.stream(
                        "POST",
                        url,
                        content=payload,
                        headers=headers,
                    ) as response,
                ):
                    status = response.status_code
                    response_headers = dict(response.headers)
                    if expected_id is None:
                        content = await _read_bounded(
                            response, self._max_response_bytes
                        )
                        return _HttpOutcome(
                            status,
                            response_headers,
                            body=content,
                        )
                    if status >= 400:
                        content = await _read_bounded(
                            response, self._max_response_bytes
                        )
                        failure: JsonRpcFailure | None = None
                        if content:
                            try:
                                raw: object = strict_json_loads(content)
                            except ValueError:
                                raw = None
                            if raw is not None:
                                failure = try_parse_jsonrpc_error_any_id(
                                    raw, http_status=status
                                )
                        return _HttpOutcome(
                            status,
                            response_headers,
                            failure=failure,
                            body=content,
                        )
                    if 200 <= status < 300:
                        content_type = _content_type(response_headers)
                        if content_type == "text/event-stream":
                            parsed = await self._parse_sse_response(
                                response,
                                expected_id=expected_id,
                                http_status=status,
                            )
                            return _HttpOutcome(
                                status,
                                response_headers,
                                response=parsed,
                            )
                        content = await _read_bounded(
                            response, self._max_response_bytes
                        )
                        if content_type != "application/json":
                            raise TransportUnavailable(
                                "transport_invalid_response",
                                http_status=status,
                            )
                        try:
                            raw_response: object = strict_json_loads(content)
                        except ValueError as exc:
                            raise TransportUnavailable(
                                "transport_invalid_response",
                                http_status=status,
                            ) from exc
                        parsed = parse_jsonrpc_response(
                            raw_response,
                            expected_id,
                            http_status=status,
                        )
                        return _HttpOutcome(
                            status,
                            response_headers,
                            response=parsed,
                        )
                    raise TransportUnavailable(
                        "transport_invalid_response",
                        http_status=status,
                    )
        except TransportUnavailable:
            raise
        except httpx2.TimeoutException as exc:
            raise TransportTimeout("transport_timeout") from exc
        except TimeoutError as exc:
            raise TransportTimeout("transport_timeout") from exc
        except httpx2.HTTPError as exc:
            raise TransportUnavailable("transport_unavailable") from exc

    async def _parse_sse_response(
        self,
        response: httpx2.Response,
        *,
        expected_id: int,
        http_status: int,
    ) -> JsonRpcResponse:
        parser = SSEParser(max_event_bytes=self._max_response_bytes)
        total_bytes = 0
        buffer = bytearray()

        def handle_event(data: str) -> JsonRpcResponse | None:
            try:
                raw: object = strict_json_loads(data)
            except ValueError as exc:
                raise TransportUnavailable(
                    "transport_invalid_response",
                    http_status=http_status,
                ) from exc
            if not isinstance(raw, dict):
                raise TransportUnavailable(
                    "transport_invalid_response",
                    http_status=http_status,
                )
            if "method" in raw:
                # Notifications and server-to-client requests are ignored.
                return None
            if not _response_id_matches(raw, expected_id):
                if "id" not in raw:
                    raise TransportUnavailable(
                        "transport_invalid_response",
                        http_status=http_status,
                    )
                return None
            return parse_jsonrpc_response(
                raw,
                expected_id,
                http_status=http_status,
            )

        def feed(line_bytes: bytes) -> JsonRpcResponse | None:
            try:
                line = line_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise TransportUnavailable(
                    "transport_invalid_response",
                    http_status=http_status,
                ) from exc
            event = parser.feed_line(line + "\n")
            if event is None:
                return None
            return handle_event(event.data)

        try:
            async for chunk in response.aiter_bytes():
                total_bytes += len(chunk)
                if total_bytes > self._max_response_bytes:
                    raise TransportUnavailable("response_too_large")
                buffer.extend(chunk)
                while True:
                    newline = buffer.find(b"\n")
                    if newline == -1:
                        break
                    line_bytes = bytes(buffer[:newline])
                    del buffer[: newline + 1]
                    if line_bytes.endswith(b"\r"):
                        line_bytes = line_bytes[:-1]
                    parsed = feed(line_bytes)
                    if parsed is not None:
                        return parsed
            if buffer:
                line_bytes = bytes(buffer)
                if line_bytes.endswith(b"\r"):
                    line_bytes = line_bytes[:-1]
                parsed = feed(line_bytes)
                if parsed is not None:
                    return parsed
            final_event = parser.finish()
            if final_event is not None:
                parsed = handle_event(final_event.data)
                if parsed is not None:
                    return parsed
        except httpx2.TimeoutException as exc:
            raise TransportTimeout("transport_timeout") from exc
        except httpx2.HTTPError as exc:
            raise TransportUnavailable("transport_unavailable") from exc
        raise TransportUnavailable(
            "transport_invalid_response",
            http_status=http_status,
        )

    async def _send_request(
        self,
        method: str,
        params: Mapping[str, object] | None,
        *,
        era_state: _EraState,
        extra_headers: Mapping[str, str] | None = None,
        include_protocol: bool = True,
    ) -> _HttpOutcome:
        request_params: dict[str, object] = (
            dict(params) if params is not None else {}
        )
        if era_state.era == "latest":
            request_params["_meta"] = latest_meta(era_state.version)
        for attempt in range(2):
            request_id = next(_ID_COUNTER)
            envelope = request_envelope(request_id, method, request_params)
            url, auth_headers = await self._request_target()
            headers = self._base_headers(
                era_state,
                method=method,
                include_protocol=include_protocol,
            )
            headers.update(auth_headers)
            if era_state.era == "latest":
                if method in _MRTR_NAME_METHODS or method == "resources/read":
                    raw_name = (
                        request_params.get("uri")
                        if method == "resources/read"
                        else request_params.get("name")
                    )
                    if isinstance(raw_name, str):
                        try:
                            headers[MCP_NAME_HEADER] = encode_mcp_name(raw_name)
                        except ValueError as exc:
                            raise TransportUnavailable(
                                "invalid_arguments"
                            ) from exc
                if extra_headers:
                    headers.update(extra_headers)
            outcome = await self._post_envelope(
                url,
                headers,
                envelope,
                expected_id=request_id,
            )
            if (
                attempt == 0
                and outcome.status == 401
                and self._oauth_retry_eligible()
            ):
                self._clear_oauth2_cache()
                continue
            return outcome
        raise TransportUnavailable("transport_unavailable")

    async def _send_notification(
        self,
        method: str,
        params: Mapping[str, object] | None,
        *,
        era_state: _EraState,
        include_protocol: bool = True,
    ) -> _HttpOutcome:
        for attempt in range(2):
            envelope = notification_envelope(method, params)
            url, auth_headers = await self._request_target()
            headers = self._base_headers(
                era_state,
                method=None,
                include_protocol=include_protocol,
            )
            headers.update(auth_headers)
            outcome = await self._post_envelope(
                url,
                headers,
                envelope,
                expected_id=None,
            )
            if (
                attempt == 0
                and outcome.status == 401
                and self._oauth_retry_eligible()
            ):
                self._clear_oauth2_cache()
                continue
            return outcome
        raise TransportUnavailable("transport_unavailable")

    async def _send_initialize(
        self, params: Mapping[str, object]
    ) -> _HttpOutcome:
        placeholder = _EraState(
            era="legacy",
            version=PROTOCOL_VERSION_LEGACY,
        )
        try:
            return await self._send_request(
                "initialize",
                params,
                era_state=placeholder,
                include_protocol=False,
            )
        except TransportUnavailable as exc:
            if exc.code == "transport_invalid_response":
                raise TransportUnavailable(
                    "legacy_http_sse_unsupported",
                    http_status=exc.http_status,
                ) from None
            raise

    async def _send_legacy_initialized(self, state: _EraState) -> None:
        outcome = await self._send_notification(
            "notifications/initialized",
            None,
            era_state=state,
        )
        if outcome.status != 202 or outcome.body:
            raise TransportUnavailable(
                "transport_invalid_response",
                http_status=outcome.status,
            )

    async def _legacy_handshake(self) -> _EraState:
        outcome = await self._send_initialize(
            legacy_initialize_params(PROTOCOL_VERSION_LEGACY)
        )
        if outcome.status in (404, 405):
            code = "http_method_not_allowed" if outcome.status == 405 else "http_not_found"
            raise TransportUnavailable(code, http_status=outcome.status)
        if outcome.status >= 400:
            failure = _outcome_failure(outcome)
            if failure is not None:
                code = failure.code
                raise TransportUnavailable(
                    jsonrpc_error_code_to_transport_code(code),
                    http_status=outcome.status,
                    jsonrpc_code=code,
                )
            raise TransportUnavailable(
                "legacy_http_sse_unsupported",
                http_status=outcome.status,
            )
        failure = _outcome_failure(outcome)
        if failure is not None:
            code = failure.code
            raise TransportUnavailable(
                jsonrpc_error_code_to_transport_code(code),
                http_status=outcome.status,
                jsonrpc_code=code,
            )
        if outcome.response is None or outcome.response.result is None:
            raise TransportUnavailable(
                "transport_invalid_response",
                http_status=outcome.status,
            )
        result = outcome.response.result
        validate_result_type(result, method="initialize")
        version = result.get("protocolVersion")
        if not isinstance(version, str):
            raise TransportUnavailable(
                "transport_invalid_response",
                http_status=outcome.status,
            )
        if version == PROTOCOL_VERSION_DEPRECATED_SSE:
            raise TransportUnavailable("legacy_http_sse_unsupported")
        if version not in LEGACY_PROTOCOL_VERSIONS:
            raise TransportUnavailable("unsupported_protocol_version")
        session_id = _header_value(outcome.headers, MCP_SESSION_ID_HEADER)
        state = _EraState(
            era="legacy",
            version=version,
            session_id=session_id or None,
        )
        await self._send_legacy_initialized(state)
        return state

    async def _discover_era(self) -> _EraState:
        cache_key = self._era_cache_key()
        latest_state = _EraState(
            era="latest",
            version=PROTOCOL_VERSION_LATEST,
        )
        attempts = 0
        while True:
            attempts += 1
            try:
                outcome = await self._send_request(
                    "server/discover",
                    {},
                    era_state=latest_state,
                )
            except TransportUnavailable as exc:
                if exc.code == "transport_invalid_response":
                    return await self._legacy_handshake()
                raise
            if outcome.status in (401, 403):
                raise _outcome_error(outcome)
            failure = _outcome_failure(outcome)
            if failure is not None:
                code = failure.code
                if code == MCP_UNSUPPORTED_PROTOCOL_VERSION:
                    supported = _supported_versions(failure)
                    if PROTOCOL_VERSION_LATEST in supported and attempts == 1:
                        continue
                    if any(
                        version in LEGACY_PROTOCOL_VERSIONS
                        for version in supported
                    ):
                        return await self._legacy_handshake()
                    raise TransportUnavailable(
                        "unsupported_protocol_version",
                        http_status=outcome.status,
                        jsonrpc_code=code,
                    )
                if code in RECOGNIZED_LATEST_ERRORS:
                    _ERA_CACHE[cache_key] = latest_state
                    raise TransportUnavailable(
                        jsonrpc_error_code_to_transport_code(code),
                        http_status=outcome.status,
                        jsonrpc_code=code,
                    )
                return await self._legacy_handshake()
            if (
                outcome.response is not None
                and outcome.response.result is not None
            ):
                try:
                    outcome_era = _discover_outcome(
                        outcome.response.result
                    )
                except _InvalidDiscoverResult:
                    return await self._legacy_handshake()
                if outcome_era == "latest":
                    return latest_state
                return await self._legacy_handshake()
            return await self._legacy_handshake()

    async def _ensure_era(
        self, *, force: bool = False
    ) -> tuple[_EraState, bool]:
        cache_key = self._era_cache_key()
        if force:
            _ERA_CACHE.pop(cache_key, None)
        else:
            cached = _ERA_CACHE.get(cache_key)
            if cached is not None:
                return cached, True
        state = await self._discover_era()
        _ERA_CACHE[cache_key] = state
        return state, False

    async def _request_method(
        self,
        method: str,
        params: Mapping[str, object] | None,
        *,
        extra_headers: Mapping[str, str] | None = None,
        allow_cached_recovery: bool = True,
        initial_state: _EraState | None = None,
        initial_cached: bool | None = None,
    ) -> tuple[_HttpOutcome, _EraState, bool]:
        cache_key = self._era_cache_key()
        if initial_state is not None and initial_cached is not None:
            state = initial_state
            cached = initial_cached
        else:
            state, cached = await self._ensure_era()
        retried = False
        while True:
            try:
                outcome = await self._send_request(
                    method,
                    params,
                    era_state=state,
                    extra_headers=extra_headers,
                )
            except TransportUnavailable as exc:
                if (
                    exc.code == "transport_invalid_response"
                    and allow_cached_recovery
                    and cached
                    and not retried
                ):
                    retried = True
                    state, cached = await self._ensure_era(force=True)
                    continue
                raise
            if outcome.status in (401, 403):
                return outcome, state, cached
            failure = _outcome_failure(outcome)
            if (
                failure is not None
                and failure.code == MCP_UNSUPPORTED_PROTOCOL_VERSION
            ):
                if retried:
                    return outcome, state, cached
                supported = _supported_versions(failure)
                if (
                    state.era == "latest"
                    and PROTOCOL_VERSION_LATEST in supported
                ):
                    retried = True
                    continue
                if state.era == "legacy" and (
                    PROTOCOL_VERSION_LATEST in supported
                ):
                    retried = True
                    state, cached = await self._ensure_era(force=True)
                    continue
                if any(
                    version in LEGACY_PROTOCOL_VERSIONS
                    for version in supported
                ):
                    retried = True
                    _ERA_CACHE.pop(cache_key, None)
                    state, cached = await self._ensure_era(force=True)
                    continue
                return outcome, state, cached
            if (
                allow_cached_recovery
                and cached
                and not retried
                and failure is None
                and outcome.status in _BARE_ERA_RECOVERY_STATUSES
            ):
                retried = True
                state, cached = await self._ensure_era(force=True)
                continue
            return outcome, state, cached

    @staticmethod
    def _raise_for_outcome(
        outcome: _HttpOutcome, *, method: str
    ) -> Mapping[str, object]:
        failure = _outcome_failure(outcome)
        if failure is not None:
            raise _outcome_error(outcome)
        if outcome.status >= 400:
            raise TransportUnavailable(
                "transport_error", http_status=outcome.status
            )
        response = outcome.response
        if response is None or response.result is None:
            raise TransportUnavailable(
                "transport_invalid_response",
                http_status=outcome.status,
            )
        result = response.result
        validate_result_type(result, method=method)
        return result

    async def _list_tools_inner(
        self,
        *,
        bypass_cache: bool,
        initial_state: _EraState | None = None,
        initial_cached: bool | None = None,
    ) -> list[dict[str, object]]:
        collected: list[dict[str, object]] = []
        total_size = 0
        cursor: str | None = None
        pages = 0
        if initial_state is not None and initial_cached is not None:
            state = initial_state
            cached = initial_cached
        else:
            state, cached = await self._ensure_era()
        while True:
            if pages >= MAX_TOOLS_LIST_PAGES:
                raise TransportUnavailable("tools_list_limit_exceeded")
            pages += 1
            page_params: dict[str, object] = (
                {"cursor": cursor} if cursor is not None else {}
            )
            cache_key = ResponseCache.key(
                endpoint=self.endpoint,
                protocol_version=state.version,
                method="tools/list",
                params=page_params,
                auth_context_key=self._auth_context_key(),
            )
            result: Mapping[str, object] | None = None
            if not bypass_cache:
                cached_value = _HTTP_RESPONSE_CACHE.get(cache_key)
                if isinstance(cached_value, Mapping):
                    result = cast("Mapping[str, object]", cached_value)
            if result is None:
                outcome, final_state, final_cached = await self._request_method(
                    "tools/list",
                    page_params,
                    allow_cached_recovery=True,
                    initial_state=state,
                    initial_cached=cached,
                )
                previous_version = state.version
                state = final_state
                cached = final_cached
                if final_state.version != previous_version:
                    cache_key = ResponseCache.key(
                        endpoint=self.endpoint,
                        protocol_version=final_state.version,
                        method="tools/list",
                        params=page_params,
                        auth_context_key=self._auth_context_key(),
                    )
                result = self._raise_for_outcome(
                    outcome, method="tools/list"
                )
                ttl_ms, _scope = ResponseCache.parse_hints(result)
                _HTTP_RESPONSE_CACHE.put(
                    cache_key,
                    dict(result),
                    ttl_ms=ttl_ms,
                )
            validate_result_type(result, method="tools/list")
            total_size += _serialized_size(result)
            if total_size > 4 * self._max_response_bytes:
                raise TransportUnavailable("response_too_large")
            raw_tools = result.get("tools")
            if not isinstance(raw_tools, list):
                raise TransportUnavailable("transport_invalid_response")
            if len(collected) + len(raw_tools) > MAX_TOOLS_COUNT:
                raise TransportUnavailable("tools_list_limit_exceeded")
            for item in raw_tools:
                if not isinstance(item, dict):
                    raise TransportUnavailable(
                        "transport_invalid_response"
                    )
                tool = dict(item)
                try:
                    extract_header_annotations(tool.get("inputSchema"))
                except HeaderSchemaError as exc:
                    logger.warning(
                        "mcp_tool_excluded reason=%s", exc.reason
                    )
                    continue
                collected.append(tool)
            if "nextCursor" not in result:
                break
            next_cursor = result["nextCursor"]
            if not isinstance(next_cursor, str):
                raise TransportUnavailable("transport_invalid_response")
            cursor = next_cursor
        return collected

    async def list_tools(
        self, *, bypass_cache: bool = False
    ) -> list[dict[str, object]]:
        async with self._semaphore:
            state, cached = await self._ensure_era()
            return await self._list_tools_inner(
                bypass_cache=bypass_cache,
                initial_state=state,
                initial_cached=cached,
            )

    async def list_widgets(self) -> list[dict[str, object]]:
        async with self._semaphore:
            state, cached = await self._ensure_era()
            outcome, _state, _cached = await self._request_method(
                "widgets/list",
                {},
                allow_cached_recovery=True,
                initial_state=state,
                initial_cached=cached,
            )
            failure = _outcome_failure(outcome)
            if outcome.status == 404:
                return []
            if (
                failure is not None
                and failure.code in _WIDGET_UNSUPPORTED_CODES
            ):
                return []
            result = self._raise_for_outcome(outcome, method="widgets/list")
            raw_widgets = result.get("widgets")
            if not isinstance(raw_widgets, list):
                raise TransportUnavailable("transport_invalid_response")
            widgets: list[dict[str, object]] = []
            for item in raw_widgets:
                if not isinstance(item, dict):
                    raise TransportUnavailable(
                        "transport_invalid_response"
                    )
                widgets.append(dict(item))
            return widgets

    async def _list_collection_inner(
        self,
        method: str,
        key: str,
        *,
        max_count: int,
        max_pages: int,
        bypass_cache: bool,
        initial_state: _EraState | None = None,
        initial_cached: bool | None = None,
    ) -> list[dict[str, object]]:
        collected: list[dict[str, object]] = []
        total_size = 0
        cursor: str | None = None
        pages = 0
        if initial_state is not None and initial_cached is not None:
            state = initial_state
            cached = initial_cached
        else:
            state, cached = await self._ensure_era()
        while True:
            if pages >= max_pages:
                raise TransportUnavailable("list_limit_exceeded")
            pages += 1
            page_params: dict[str, object] = (
                {"cursor": cursor} if cursor is not None else {}
            )
            cache_key = ResponseCache.key(
                endpoint=self.endpoint,
                protocol_version=state.version,
                method=method,
                params=page_params,
                auth_context_key=self._auth_context_key(),
            )
            result: Mapping[str, object] | None = None
            if not bypass_cache:
                cached_value = _HTTP_RESPONSE_CACHE.get(cache_key)
                if isinstance(cached_value, Mapping):
                    result = cast("Mapping[str, object]", cached_value)
            if result is None:
                outcome, final_state, final_cached = await self._request_method(
                    method,
                    page_params,
                    allow_cached_recovery=True,
                    initial_state=state,
                    initial_cached=cached,
                )
                previous_version = state.version
                state = final_state
                cached = final_cached
                if final_state.version != previous_version:
                    cache_key = ResponseCache.key(
                        endpoint=self.endpoint,
                        protocol_version=final_state.version,
                        method=method,
                        params=page_params,
                        auth_context_key=self._auth_context_key(),
                    )
                result = self._raise_for_outcome(outcome, method=method)
                ttl_ms, _scope = ResponseCache.parse_hints(result)
                _HTTP_RESPONSE_CACHE.put(
                    cache_key,
                    dict(result),
                    ttl_ms=ttl_ms,
                )
            validate_result_type(result, method=method)
            total_size += _serialized_size(result)
            if total_size > 4 * self._max_response_bytes:
                raise TransportUnavailable("response_too_large")
            raw_items = result.get(key)
            if not isinstance(raw_items, list):
                raise TransportUnavailable("transport_invalid_response")
            if len(collected) + len(raw_items) > max_count:
                raise TransportUnavailable("list_limit_exceeded")
            for item in raw_items:
                if not isinstance(item, dict):
                    raise TransportUnavailable("transport_invalid_response")
                collected.append(dict(item))
            if "nextCursor" not in result:
                break
            next_cursor = result["nextCursor"]
            if not isinstance(next_cursor, str):
                raise TransportUnavailable("transport_invalid_response")
            cursor = next_cursor
        return collected

    async def list_prompts(self, *, bypass_cache: bool = False) -> list[dict[str, object]]:
        async with self._semaphore:
            state, cached = await self._ensure_era()
            return await self._list_collection_inner(
                "prompts/list",
                "prompts",
                max_count=MAX_PROMPTS_COUNT,
                max_pages=MAX_PROMPTS_LIST_PAGES,
                bypass_cache=bypass_cache,
                initial_state=state,
                initial_cached=cached,
            )

    async def list_resources(self, *, bypass_cache: bool = False) -> list[dict[str, object]]:
        async with self._semaphore:
            state, cached = await self._ensure_era()
            return await self._list_collection_inner(
                "resources/list",
                "resources",
                max_count=MAX_RESOURCES_COUNT,
                max_pages=MAX_PROMPTS_LIST_PAGES,
                bypass_cache=bypass_cache,
                initial_state=state,
                initial_cached=cached,
            )

    async def list_resource_templates(
        self, *, bypass_cache: bool = False
    ) -> list[dict[str, object]]:
        async with self._semaphore:
            state, cached = await self._ensure_era()
            return await self._list_collection_inner(
                "resources/templates/list",
                "resourceTemplates",
                max_count=MAX_RESOURCE_TEMPLATES_COUNT,
                max_pages=MAX_PROMPTS_LIST_PAGES,
                bypass_cache=bypass_cache,
                initial_state=state,
                initial_cached=cached,
            )

    async def get_prompt(
        self, name: str, arguments: Mapping[str, str]
    ) -> MCPPromptResult:
        async with self._semaphore:
            outcome, _state, _cached = await self._request_method(
                "prompts/get",
                {"name": name, "arguments": dict(arguments)},
                allow_cached_recovery=True,
            )
            result = self._raise_for_outcome(outcome, method="prompts/get")
            return parse_get_prompt_result(result)

    async def read_resource(self, uri: str) -> MCPResourceResult:
        async with self._semaphore:
            outcome, _state, _cached = await self._request_method(
                "resources/read",
                {"uri": uri},
                allow_cached_recovery=True,
            )
            result = self._raise_for_outcome(outcome, method="resources/read")
            return parse_read_resource_result(result)

    async def call_tool(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        tool_schema: Mapping[str, object] | None = None,
    ) -> MCPToolCallOutcome:
        async with self._semaphore:
            arguments_dict = dict(arguments)
            param_headers: dict[str, str] = {}
            if tool_schema is not None:
                try:
                    annotations = extract_header_annotations(tool_schema)
                except HeaderSchemaError as exc:
                    raise TransportUnavailable(
                        "header_mismatch",
                        jsonrpc_code=MCP_HEADER_MISMATCH,
                    ) from exc
                try:
                    param_headers = mirror_param_headers(
                        annotations, arguments_dict
                    )
                except ValueError as exc:
                    raise TransportUnavailable(
                        "invalid_arguments"
                    ) from exc
            params: dict[str, object] = {
                "name": name,
                "arguments": arguments_dict,
            }
            outcome, state, _cached = await self._request_method(
                "tools/call",
                params,
                extra_headers=param_headers,
                allow_cached_recovery=False,
            )
            failure = _outcome_failure(outcome)
            if (
                state.era == "latest"
                and outcome.status == 400
                and failure is not None
                and failure.code == MCP_HEADER_MISMATCH
            ):
                tools = await self._list_tools_inner(bypass_cache=True)
                refreshed_state, _cached = await self._ensure_era()
                new_headers: dict[str, str] = {}
                if refreshed_state.era == "latest":
                    tool = next(
                        (
                            item
                            for item in tools
                            if item.get("name") == name
                        ),
                        None,
                    )
                    if tool is None:
                        raise TransportUnavailable(
                            "header_mismatch",
                            http_status=outcome.status,
                            jsonrpc_code=MCP_HEADER_MISMATCH,
                        )
                    raw_schema = tool.get("inputSchema")
                    schema = (
                        cast("Mapping[str, object]", raw_schema)
                        if isinstance(raw_schema, Mapping)
                        else None
                    )
                    try:
                        annotations = extract_header_annotations(schema)
                    except HeaderSchemaError as exc:
                        raise TransportUnavailable(
                            "header_mismatch",
                            http_status=outcome.status,
                            jsonrpc_code=MCP_HEADER_MISMATCH,
                        ) from exc
                    try:
                        new_headers = mirror_param_headers(
                            annotations, arguments_dict
                        )
                    except ValueError as exc:
                        raise TransportUnavailable(
                            "invalid_arguments"
                        ) from exc
                outcome = await self._send_request(
                    "tools/call",
                    params,
                    era_state=refreshed_state,
                    extra_headers=new_headers,
                )
                failure = _outcome_failure(outcome)
                if (
                    failure is not None
                    and failure.code == MCP_HEADER_MISMATCH
                ):
                    raise TransportUnavailable(
                        "header_mismatch",
                        http_status=outcome.status,
                        jsonrpc_code=MCP_HEADER_MISMATCH,
                    )
            result = self._raise_for_outcome(outcome, method="tools/call")
            return parse_call_tool_result(result)


def close_integration_transport(integration: Integration) -> None:
    """Close STDIO processes and evict cached HTTP era/session state."""
    endpoint = integration.endpoint
    if endpoint:
        stale_keys = [key for key in _ERA_CACHE if key[1] == endpoint]
        for key in stale_keys:
            _ERA_CACHE.pop(key, None)
    _close_stdio_integration_transport(integration)


def build_transport(
    integration: Integration,
    *,
    command_allowlist: frozenset[str],
    cwd_allowlist: frozenset[str] = frozenset(),
    secret: str | None = None,
    timeout: float = 10.0,
    max_concurrency: int = 4,
    max_response_bytes: int = MAX_MCP_RESPONSE_BYTES,
    http_transport: httpx2.AsyncBaseTransport | None = None,
    validator: SafeDestinationValidator | None = None,
) -> MCPTransport:
    """Build the transport adapter for an already-allowlisted integration."""
    if integration.kind is IntegrationKind.MCP_HTTP:
        return StreamableHttpTransport(
            integration,
            secret=secret,
            transport=http_transport,
            validator=validator,
            timeout=timeout,
            max_concurrency=max_concurrency,
            max_response_bytes=max_response_bytes,
        )
    if integration.kind is IntegrationKind.MCP_STDIO:
        return StdioTransport(
            integration,
            command_allowlist=command_allowlist,
            cwd_allowlist=cwd_allowlist,
            timeout=timeout,
            max_concurrency=1,
            max_response_bytes=max_response_bytes,
        )
    raise ValueError("unsupported_transport")


__all__ = [
    "MAX_MCP_RESPONSE_BYTES",
    "MCPInputRequired",
    "MCPToolCallOutcome",
    "MCPTransport",
    "MockMCPTransport",
    "StdioTransport",
    "StreamableHttpTransport",
    "TransportTimeout",
    "TransportUnavailable",
    "build_transport",
    "close_integration_transport",
    "reset_stdio_processes",
    "reset_transport_caches",
    "validate_cwd_registration",
    "validate_cwd_runtime",
    "validate_mcp_destination",
]
