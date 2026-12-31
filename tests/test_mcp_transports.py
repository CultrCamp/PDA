"""Seam: MCP transport adapters — STDIO and Streamable HTTP (ADR-006/016, FR-11)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import subprocess
import sys
import threading
from collections.abc import Callable, Coroutine, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest

import pda_mcp.stdio as stdio_module
from pda_mcp.model import Integration, IntegrationKind, IntegrationSource
from pda_mcp.oauth import exchange_authorization_code, refresh_authorization_code_token
from pda_mcp.protocol import (
    JSONRPC_INVALID_PARAMS,
    JSONRPC_METHOD_NOT_FOUND,
    MAX_TOOLS_COUNT,
    MAX_TOOLS_LIST_PAGES,
    MCP_HEADER_MISMATCH,
    MCP_METHOD_HEADER,
    MCP_MISSING_REQUIRED_CLIENT_CAPABILITY,
    MCP_NAME_HEADER,
    MCP_PARAM_PREFIX,
    MCP_PROTOCOL_VERSION_HEADER,
    MCP_SESSION_ID_HEADER,
    MCP_UNSUPPORTED_PROTOCOL_VERSION,
    META_CLIENT_CAPABILITIES,
    META_CLIENT_INFO,
    META_PROTOCOL_VERSION,
    PROTOCOL_VERSION_DEPRECATED_SSE,
    PROTOCOL_VERSION_LATEST,
    PROTOCOL_VERSION_LEGACY,
    PROTOCOL_VERSION_LEGACY_ALT,
    MCPInputRequired,
    MCPToolCallOutcome,
    encode_header_value,
)
from pda_mcp.transports import (
    MockMCPTransport,
    StdioTransport,
    StreamableHttpTransport,
    TransportTimeout,
    TransportUnavailable,
    build_transport,
    reset_transport_caches,
)
from pda_notifications.channels.safe_destination import SafeDestinationValidator


def _public_validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def _mapped_validator(mapping: dict[str, set[str]]) -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del port
        return set(mapping.get(host, {"93.184.216.34"}))

    return SafeDestinationValidator(resolve_ips=resolve)


def _integration(**overrides: object) -> Integration:
    now = datetime.now(UTC)
    data: dict[str, object] = {
        "id": uuid4(),
        "owner_id": uuid4(),
        "label": "monitoring",
        "kind": IntegrationKind.MCP_HTTP,
        "source": IntegrationSource.USER,
        "endpoint": "https://mcp.example.test/mcp",
        "enabled": True,
        "created_at": now,
        "updated_at": now,
    }
    data.update(overrides)
    return Integration.model_validate(data)


type _AsyncHandler = Callable[
    [httpx2.Request], Coroutine[Any, Any, httpx2.Response]
]

_LATEST_DISCOVER: dict[str, object] = {
    "resultType": "complete",
    "supportedVersions": [PROTOCOL_VERSION_LATEST, PROTOCOL_VERSION_LEGACY],
    "capabilities": {"tools": {}},
    "_meta": {
        "io.modelcontextprotocol/serverInfo": {"name": "fake", "version": "1"}
    },
    "ttlMs": 0,
    "cacheScope": "private",
}
_CALL_RESULT: dict[str, object] = {
    "resultType": "complete",
    "content": [{"type": "text", "text": "ok"}],
    "structuredContent": {"ok": True},
}
_LEGACY_INITIALIZE: dict[str, object] = {
    "protocolVersion": PROTOCOL_VERSION_LEGACY,
    "capabilities": {"tools": {}},
    "serverInfo": {"name": "fake", "version": "1"},
}


@pytest.fixture(autouse=True)
def _reset_transports() -> Iterator[None]:
    reset_transport_caches()
    yield
    reset_transport_caches()


def _request_body(request: httpx2.Request) -> dict[str, object]:
    raw = json.loads(request.content)
    assert isinstance(raw, dict)
    return raw


def _jsonrpc_result(
    request: httpx2.Request,
    result: dict[str, object],
    *,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    body = _request_body(request)
    return httpx2.Response(
        status,
        json={"jsonrpc": "2.0", "id": body.get("id"), "result": result},
        headers=headers,
    )


def _jsonrpc_error(
    request: httpx2.Request,
    code: int,
    *,
    status: int = 200,
    data: object = None,
    message: str = "error",
    headers: dict[str, str] | None = None,
) -> httpx2.Response:
    body = _request_body(request)
    error: dict[str, object] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return httpx2.Response(
        status,
        json={"jsonrpc": "2.0", "id": body.get("id"), "error": error},
        headers=headers,
    )


def _latest_handler(
    calls: list[httpx2.Request],
    *,
    tools: list[dict[str, object]] | None = None,
    call_result: dict[str, object] | None = None,
    widgets: list[dict[str, object]] | None = None,
    prompts: list[dict[str, object]] | None = None,
    resources: list[dict[str, object]] | None = None,
    resource_templates: list[dict[str, object]] | None = None,
    prompt_results: dict[str, dict[str, object]] | None = None,
    resource_results: dict[str, dict[str, object]] | None = None,
    discover_result: dict[str, object] | None = None,
    tools_result: dict[str, object] | None = None,
) -> _AsyncHandler:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        body = _request_body(request)
        method = body.get("method")
        if method == "server/discover":
            return _jsonrpc_result(
                request, dict(discover_result or _LATEST_DISCOVER)
            )
        if method == "tools/list":
            if tools_result is not None:
                return _jsonrpc_result(request, dict(tools_result))
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "tools": [dict(tool) for tool in tools or []],
                    "ttlMs": 0,
                    "cacheScope": "private",
                },
            )
        if method == "widgets/list":
            if widgets is None:
                return _jsonrpc_error(
                    request, JSONRPC_METHOD_NOT_FOUND, status=404
                )
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "widgets": [dict(widget) for widget in widgets],
                },
            )
        if method == "prompts/list":
            if prompts is None:
                return _jsonrpc_error(
                    request, JSONRPC_METHOD_NOT_FOUND, status=404
                )
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "prompts": [dict(prompt) for prompt in prompts],
                    "ttlMs": 0,
                    "cacheScope": "private",
                },
            )
        if method == "resources/list":
            if resources is None:
                return _jsonrpc_error(
                    request, JSONRPC_METHOD_NOT_FOUND, status=404
                )
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "resources": [dict(resource) for resource in resources],
                    "ttlMs": 0,
                    "cacheScope": "private",
                },
            )
        if method == "resources/templates/list":
            if resource_templates is None:
                return _jsonrpc_error(
                    request, JSONRPC_METHOD_NOT_FOUND, status=404
                )
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "resourceTemplates": [
                        dict(template) for template in resource_templates
                    ],
                    "ttlMs": 0,
                    "cacheScope": "private",
                },
            )
        if method == "prompts/get":
            params = body.get("params")
            name = params.get("name") if isinstance(params, dict) else None
            if not isinstance(name, str) or prompt_results is None or name not in prompt_results:
                return _jsonrpc_error(request, JSONRPC_INVALID_PARAMS)
            return _jsonrpc_result(request, dict(prompt_results[name]))
        if method == "resources/read":
            params = body.get("params")
            uri = params.get("uri") if isinstance(params, dict) else None
            if not isinstance(uri, str) or resource_results is None or uri not in resource_results:
                return _jsonrpc_error(request, JSONRPC_INVALID_PARAMS)
            return _jsonrpc_result(request, dict(resource_results[uri]))
        if method == "tools/call":
            return _jsonrpc_result(
                request, dict(call_result or _CALL_RESULT)
            )
        return _jsonrpc_error(request, JSONRPC_METHOD_NOT_FOUND, status=404)

    return handler


def _ok_handler(calls: list[httpx2.Request]) -> _AsyncHandler:
    return _latest_handler(calls)


def _oauth_handler(calls: list[httpx2.Request], token: str) -> _AsyncHandler:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        if str(request.url).endswith("/token"):
            return httpx2.Response(
                200,
                json={
                    "access_token": token,
                    "refresh_token": "refresh-token",
                    "expires_in": 3600,
                },
            )
        body = _request_body(request)
        if body.get("method") == "server/discover":
            return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
        if body.get("method") == "tools/call":
            return _jsonrpc_result(request, dict(_CALL_RESULT))
        return _jsonrpc_result(
            request,
            {
                "resultType": "complete",
                "tools": [],
                "ttlMs": 0,
                "cacheScope": "private",
            },
        )

    return handler


def _assert_ok_outcome(outcome: object) -> None:
    assert isinstance(outcome, MCPToolCallOutcome)
    assert outcome.is_error is False
    assert outcome.has_structured_content is True
    assert outcome.structured_content == {"ok": True}


def test_mock_transport_is_isolated_and_returns_configured_results() -> None:
    async def exercise() -> None:
        transport = MockMCPTransport(
            tools=[{"name": "status", "description": "read"}],
            widgets=[{"widget_id": "card", "mode": "template", "template": "<p>x</p>"}],
            results={"status": {"state": "ok"}},
        )
        assert [t["name"] for t in await transport.list_tools()] == ["status"]
        assert [w["widget_id"] for w in await transport.list_widgets()] == ["card"]
        assert await transport.call_tool("status", {}) == {"state": "ok"}
        with pytest.raises(TransportUnavailable):
            await transport.call_tool("missing", {})

    asyncio.run(exercise())


def test_http_transport_uses_allowlisted_endpoint_and_enforces_timeout() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(_ok_handler(calls)),
            validator=_public_validator(),
            timeout=5.0,
        )
        _assert_ok_outcome(await transport.call_tool("status", {}))
        assert [str(request.url) for request in calls] == [
            "https://mcp.example.test/mcp",
            "https://mcp.example.test/mcp",
        ]
        assert calls[0].headers["content-type"] == "application/json"
        assert calls[0].headers["accept"] == (
            "application/json, text/event-stream"
        )
        assert calls[0].headers[MCP_PROTOCOL_VERSION_HEADER.lower()] == (
            PROTOCOL_VERSION_LATEST
        )
        assert calls[0].headers[MCP_METHOD_HEADER.lower()] == "server/discover"
        body = _request_body(calls[0])
        assert body["jsonrpc"] == "2.0"
        assert isinstance(body["id"], int)
        params = body["params"]
        assert isinstance(params, dict)
        meta = params["_meta"]
        assert isinstance(meta, dict)
        assert meta[META_PROTOCOL_VERSION] == PROTOCOL_VERSION_LATEST
        assert meta[META_CLIENT_CAPABILITIES] == {}
        assert meta[META_CLIENT_INFO] == {"name": "pda", "version": "1.0.0"}

    asyncio.run(exercise())


def test_http_transport_reports_timeout_and_unavailable() -> None:
    async def exercise() -> None:
        async def slow(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.TimeoutException("slow")

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(slow),
            validator=_public_validator(),
            timeout=0.01,
        )
        with pytest.raises(TransportTimeout):
            await transport.call_tool("status", {})

        async def broken(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("down")

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(broken),
            validator=_public_validator(),
            timeout=1.0,
        )
        with pytest.raises(TransportUnavailable):
            await transport.call_tool("status", {})

    asyncio.run(exercise())


def test_stdio_transport_requires_allowlisted_command_and_never_uses_shell() -> None:
    async def exercise() -> None:
        with pytest.raises(ValueError, match="command_not_allowed"):
            StdioTransport(
                _integration(
                    kind=IntegrationKind.MCP_STDIO,
                    command="rm",
                    endpoint=None,
                    args=("x",),
                ),
                command_allowlist=frozenset({"python"}),
            )

    asyncio.run(exercise())


def test_concurrency_limit_serializes_calls() -> None:
    async def exercise() -> None:
        active = 0
        peak = 0

        async def handler(request: httpx2.Request) -> httpx2.Response:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.02)
            active -= 1
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(request, dict(_CALL_RESULT))

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
            max_concurrency=2,
        )
        await asyncio.gather(*(transport.call_tool("status", {}) for _ in range(5)))
        assert peak <= 2

    asyncio.run(exercise())


def test_http_transport_applies_bearer_header_and_query_auth() -> None:
    async def exercise() -> None:
        seen: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(request)
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(request, dict(_CALL_RESULT))

        async def call(integration: Integration, secret: str) -> httpx2.Request:
            transport = StreamableHttpTransport(
                integration,
                secret=secret,
                transport=httpx2.MockTransport(handler),
                validator=_public_validator(),
                timeout=5.0,
            )
            _assert_ok_outcome(await transport.call_tool("status", {}))
            return seen.pop()

        bearer = await call(_integration(auth_type="bearer"), "bearer-secret")
        assert bearer.headers["authorization"] == "Bearer bearer-secret"

        header = await call(
            _integration(auth_type="header", auth_header="X-API-Key"),
            "header-secret",
        )
        assert header.headers["x-api-key"] == "header-secret"

        query = await call(
            _integration(auth_type="query", auth_query_param="api_key"),
            "query-secret",
        )
        assert query.url.params["api_key"] == "query-secret"

    asyncio.run(exercise())


def test_http_transport_oauth2_client_credentials_sends_bearer_token() -> None:
    async def exercise() -> None:
        requests: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            requests.append(request)
            if str(request.url) == "https://auth.example.test/oauth/token":
                return httpx2.Response(
                    200, json={"access_token": "oauth-access-token", "expires_in": 3600}
                )
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(request, dict(_CALL_RESULT))

        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://auth.example.test/oauth/token",
            oauth2_client_id="client-id",
            oauth2_scope="mcp.read",
        )
        transport = StreamableHttpTransport(
            integration,
            secret="client-secret",
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        _assert_ok_outcome(await transport.call_tool("status", {}))
        token_request = requests[0]
        endpoint_requests = [
            request
            for request in requests
            if str(request.url) != "https://auth.example.test/oauth/token"
        ]
        assert len(endpoint_requests) == 2
        assert str(token_request.url) == "https://auth.example.test/oauth/token"
        assert b"grant_type=client_credentials" in token_request.content
        assert b"client_secret=client-secret" in token_request.content
        assert b"scope=mcp.read" in token_request.content
        assert b"resource=https%3A%2F%2Fmcp.example.test%2Fmcp" in token_request.content
        assert (
            endpoint_requests[-1].headers["authorization"]
            == "Bearer oauth-access-token"
        )

    asyncio.run(exercise())


def test_http_transport_oauth2_client_credentials_allows_blank_secret() -> None:
    async def exercise() -> None:
        requests: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            requests.append(request)
            if str(request.url) == "https://auth.example.test/oauth/token":
                return httpx2.Response(
                    200, json={"access_token": "oauth-access-token", "expires_in": 3600}
                )
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(request, dict(_CALL_RESULT))

        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://auth.example.test/oauth/token",
            oauth2_client_id="client-id",
        )
        transport = StreamableHttpTransport(
            integration,
            secret=None,
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        _assert_ok_outcome(await transport.call_tool("status", {}))
        token_request = requests[0]
        assert b"client_id=client-id" in token_request.content
        assert b"client_secret" not in token_request.content

    asyncio.run(exercise())


def test_http_transport_oauth2_authorization_code_uses_stored_access_token() -> None:
    async def exercise() -> None:
        seen: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(request)
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(request, dict(_CALL_RESULT))

        integration = _integration(
            auth_type="oauth2",
            oauth2_flow="authorization_code",
        )
        secret = json.dumps({"access_token": "stored-token", "expires_at": 9999999999})
        transport = StreamableHttpTransport(
            integration,
            secret=secret,
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        _assert_ok_outcome(await transport.call_tool("status", {}))
        assert seen[0].headers["authorization"] == "Bearer stored-token"

        missing = StreamableHttpTransport(
            integration,
            secret=None,
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable, match="oauth_not_authorized"):
            await missing.call_tool("status", {})

    asyncio.run(exercise())


class _FakeStdin:
    def __init__(self, *, on_write: Callable[[], None] | None = None) -> None:
        self.data = bytearray()
        self.closed = False
        self._on_write = on_write

    def write(self, data: bytes) -> int:
        self.data.extend(data)
        if self._on_write is not None:
            self._on_write()
        return len(data)

    def flush(self) -> None:
        return None

    def close(self) -> None:
        self.closed = True


class _FakeStdout:
    def __init__(
        self,
        chunks: list[bytes],
        *,
        error: BaseException | None = None,
        block: bool = False,
        gate: threading.Event | None = None,
    ) -> None:
        self._chunks = list(chunks)
        self._error = error
        self._block = block
        self._gate = gate
        self._released = threading.Event()

    def read(self, _size: int = -1) -> bytes:
        if self._error is not None:
            raise self._error
        if self._block:
            self._released.wait(timeout=30)
            return b""
        if self._gate is not None:
            self._gate.wait(timeout=30)
        if not self._chunks:
            return b""
        return self._chunks.pop(0)

    def release(self) -> None:
        self._released.set()


class _FakeProcess:
    pid = 12345

    def __init__(self, chunks: list[bytes]) -> None:
        self.returncode: int | None = None
        gate = threading.Event()
        self.stdin = _FakeStdin(on_write=gate.set)
        self.stdout = _FakeStdout(chunks, gate=gate)
        self.killed = False
        self.waited = False

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self.stdout.release()

    def wait(self, timeout: float | None = None) -> int:
        self.waited = True
        if self.returncode is None and timeout is None:
            self.returncode = 0
        return self.returncode if self.returncode is not None else 0


_FAKE_STDIO_SERVER = r'''
import json
import sys

DISCOVER = {
    "resultType": "complete",
    "supportedVersions": ["2026-07-28", "2025-06-18"],
    "capabilities": {"tools": {}},
    "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "fake", "version": "1"}},
    "ttlMs": 0,
    "cacheScope": "private",
}
TOOLS = {
    "resultType": "complete",
    "tools": [{"name": "ping", "description": "ping", "inputSchema": {"type": "object"}}],
    "ttlMs": 0,
    "cacheScope": "private",
}
CALL = {
    "resultType": "complete",
    "content": [{"type": "text", "text": "ok"}],
    "structuredContent": {"ok": True},
}
INITIALIZE = {
    "protocolVersion": "2025-06-18",
    "capabilities": {"tools": {}},
    "serverInfo": {"name": "fake", "version": "1"},
}

for raw in sys.stdin:
    raw = raw.strip()
    if not raw:
        continue
    try:
        request = json.loads(raw)
    except ValueError:
        continue
    if not isinstance(request, dict) or "id" not in request:
        continue
    method = request.get("method")
    if method == "server/discover":
        message = {"jsonrpc": "2.0", "id": request["id"], "result": DISCOVER}
    elif method == "initialize":
        message = {"jsonrpc": "2.0", "id": request["id"], "result": INITIALIZE}
    elif method == "tools/list":
        message = {"jsonrpc": "2.0", "id": request["id"], "result": TOOLS}
    elif method == "tools/call":
        message = {"jsonrpc": "2.0", "id": request["id"], "result": CALL}
    else:
        message = {
            "jsonrpc": "2.0",
            "id": request["id"],
            "error": {"code": -32601, "message": "not found"},
        }
    sys.stdout.write(json.dumps(message, separators=(",", ":")) + "\n")
    sys.stdout.flush()
'''


def _stdio_integration(
    tmp_path: Path,
    *,
    script: str = _FAKE_STDIO_SERVER,
    **overrides: object,
) -> Integration:
    args = overrides.pop("args", ("-c", script))
    return _integration(
        kind=IntegrationKind.MCP_STDIO,
        command=overrides.pop("command", sys.executable),
        endpoint=None,
        args=args,
        cwd=overrides.pop("cwd", str(tmp_path)),
        **overrides,
    )


def test_stdio_transport_uses_configured_working_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}
    real_popen = stdio_module.subprocess.Popen

    def capturing_popen(args: object, **kwargs: object) -> object:
        captured["args"] = args
        captured["kwargs"] = kwargs
        return real_popen(args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(stdio_module.subprocess, "Popen", capturing_popen)

    async def exercise() -> None:
        transport = StdioTransport(
            _stdio_integration(tmp_path),
            command_allowlist=frozenset({sys.executable}),
        )
        try:
            _assert_ok_outcome(await transport.call_tool("status", {}))
        finally:
            await transport.close()

    asyncio.run(exercise())
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["cwd"] == str(tmp_path)


def test_mcp_response_limit_default_is_one_mebibyte() -> None:
    from pda_mcp.transports import MAX_MCP_RESPONSE_BYTES

    assert MAX_MCP_RESPONSE_BYTES == 1_048_576


def test_http_transport_rejects_oversized_response_before_json_parsing() -> None:
    async def exercise() -> None:
        async def oversized(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, content=b"not-json" + b"x" * 256)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(oversized),
            validator=_public_validator(),
            timeout=5.0,
            max_response_bytes=64,
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await transport.call_tool("status", {})

        consumed: list[int] = []

        class OversizedStream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                consumed.append(1)
                yield b"x" * 128
                consumed.append(2)
                yield b"y"

            async def aclose(self) -> None:
                return None

        async def streaming(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, stream=OversizedStream())

        streamed = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(streaming),
            validator=_public_validator(),
            timeout=5.0,
            max_response_bytes=64,
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await streamed.call_tool("status", {})
        assert consumed == [1]

        recorded: list[int] = []

        async def at_limit(request: httpx2.Request) -> httpx2.Response:
            body = _request_body(request)
            result = (
                dict(_LATEST_DISCOVER)
                if body.get("method") == "server/discover"
                else dict(_CALL_RESULT)
            )
            response = _jsonrpc_result(
                request,
                result,
                headers={"content-type": "application/json"},
            )
            recorded.append(len(response.content))
            return response

        probe = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(at_limit),
            validator=_public_validator(),
            timeout=5.0,
            max_response_bytes=10_000,
        )
        _assert_ok_outcome(await probe.call_tool("status", {}))
        reset_transport_caches()
        limited = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(at_limit),
            validator=_public_validator(),
            timeout=5.0,
            max_response_bytes=max(recorded),
        )
        _assert_ok_outcome(await limited.call_tool("status", {}))

    asyncio.run(exercise())


def test_http_transport_oauth2_token_response_rejects_oversized_body() -> None:
    async def exercise() -> None:
        async def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(
                200, content=b'{"access_token":"' + b"a" * 512 + b'"}'
            )

        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://auth.example.test/oauth/token",
            oauth2_client_id="oversized-client",
            oauth2_scope="mcp.read",
        )
        transport = StreamableHttpTransport(
            integration,
            secret="oversized-secret",
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
            max_response_bytes=64,
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await transport.call_tool("status", {})

    asyncio.run(exercise())


def test_oauth_token_request_rejects_oversized_response() -> None:
    async def exercise() -> None:
        async def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(
                200, content=b'{"access_token":"' + b"a" * 512 + b'"}'
            )

        integration = _integration(
            auth_type="oauth2",
            oauth2_flow="authorization_code",
            oauth2_authorization_url="https://auth.example.test/authorize",
            oauth2_token_url="https://auth.example.test/token",
            oauth2_client_id="client-id",
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await exchange_authorization_code(
                integration,
                code="code",
                redirect_uri="https://app.example.test/callback",
                code_verifier="verifier",
                client_secret=None,
                transport=httpx2.MockTransport(handler),
                max_response_bytes=64,
                validator=_public_validator(),
            )

    asyncio.run(exercise())


_OVERSIZED_STDIO_SCRIPT = r'''
import json
import sys
import time

line = sys.stdin.readline()
if line:
    request = json.loads(line)
    response = {
        "jsonrpc": "2.0",
        "id": request["id"],
        "result": {
            "resultType": "complete",
            "supportedVersions": ["2026-07-28", "2025-06-18"],
            "capabilities": {"tools": {}},
            "ttlMs": 0,
            "cacheScope": "private",
        },
    }
    sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
    sys.stdout.flush()
line = sys.stdin.readline()
if line:
    sys.stdout.write("x" * 1024 + "\n")
    sys.stdout.flush()
time.sleep(30)
'''

_BLOCKING_STDIO_SCRIPT = r'''
import sys
import time

sys.stdin.readline()
time.sleep(30)
'''


def test_stdio_transport_rejects_oversized_response_and_kills_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    real_popen = stdio_module.subprocess.Popen
    spawned: list[subprocess.Popen[bytes]] = []

    def capturing_popen(args: object, **kwargs: object) -> subprocess.Popen[bytes]:
        process = real_popen(args, **kwargs)  # type: ignore[arg-type]
        spawned.append(process)
        return process

    monkeypatch.setattr(stdio_module.subprocess, "Popen", capturing_popen)

    async def exercise() -> None:
        transport = StdioTransport(
            _stdio_integration(
                tmp_path,
                script=_OVERSIZED_STDIO_SCRIPT,
            ),
            command_allowlist=frozenset({sys.executable}),
            max_response_bytes=512,
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await transport.list_tools()

    asyncio.run(exercise())
    assert spawned
    for process in spawned:
        process.wait(timeout=2)
        assert process.poll() is not None


def test_stdio_transport_timeout_kills_process_and_cleans_isolated_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    captured: dict[str, object] = {}
    spawned: list[subprocess.Popen[bytes]] = []
    real_popen = stdio_module.subprocess.Popen

    def capturing_popen(args: object, **kwargs: object) -> subprocess.Popen[bytes]:
        captured.setdefault("kwargs", kwargs)
        process = real_popen(args, **kwargs)  # type: ignore[arg-type]
        spawned.append(process)
        return process

    monkeypatch.setattr(stdio_module.subprocess, "Popen", capturing_popen)

    async def exercise() -> None:
        transport = StdioTransport(
            _stdio_integration(
                tmp_path,
                script=_BLOCKING_STDIO_SCRIPT,
            ),
            command_allowlist=frozenset({sys.executable}),
            timeout=0.2,
        )
        with pytest.raises(TransportTimeout):
            await transport.call_tool("status", {})

    asyncio.run(exercise())
    assert spawned
    assert all(process.poll() is not None for process in spawned)
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    env = kwargs["env"]
    assert isinstance(env, dict)
    assert not Path(env["HOME"]).exists()


def test_stdio_transport_cancellation_kills_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    process = _FakeProcess([])
    process.stdout = _FakeStdout([], block=True)

    def fake_popen(_args: object, **_kwargs: object) -> _FakeProcess:
        return process

    monkeypatch.setattr(stdio_module.subprocess, "Popen", fake_popen)

    async def exercise() -> None:
        transport = StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd=str(tmp_path),
            ),
            command_allowlist=frozenset({"python"}),
            timeout=30.0,
        )
        task = asyncio.create_task(transport.call_tool("status", {}))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(exercise())
    assert process.killed is True


def test_stdio_transport_does_not_need_event_loop_subprocess_support(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Windows reload mode runs a SelectorEventLoop that cannot spawn subprocesses."""

    async def unsupported(*_args: object, **_kwargs: object) -> None:
        raise NotImplementedError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", unsupported)

    async def exercise() -> None:
        transport = StdioTransport(
            _stdio_integration(tmp_path),
            command_allowlist=frozenset({sys.executable}),
        )
        try:
            _assert_ok_outcome(await transport.call_tool("status", {}))
        finally:
            await transport.close()

    loop_factory = asyncio.SelectorEventLoop if os.name == "nt" else None
    asyncio.run(exercise(), loop_factory=loop_factory)


def test_stdio_transport_bounds_real_subprocess_stdout(tmp_path: Path) -> None:
    script = (
        "import sys, time; "
        "sys.stdout.write('{\"result\":\"' + 'x' * 200000 + '\"}'); "
        "sys.stdout.flush(); time.sleep(30)"
    )

    async def exercise() -> None:
        transport = StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command=sys.executable,
                endpoint=None,
                args=("-c", script),
                cwd=str(tmp_path),
            ),
            command_allowlist=frozenset({sys.executable}),
            timeout=5.0,
            max_response_bytes=1024,
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await transport.call_tool("status", {})

    asyncio.run(exercise())


def test_stdio_transport_isolates_environment_and_preserves_literal_args(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    server_home = tmp_path / "server-home"
    server_home.mkdir()
    monkeypatch.setenv("HOME", str(server_home))
    monkeypatch.setenv("PDA_SECRET_TEST", "secret-value")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-value")
    captured: dict[str, object] = {}
    observed_home_exists = False
    observed_mode: int | None = None
    real_popen = stdio_module.subprocess.Popen

    def capturing_popen(args: object, **kwargs: object) -> object:
        nonlocal observed_home_exists, observed_mode
        captured["args"] = args
        captured["kwargs"] = kwargs
        env = kwargs["env"]
        assert isinstance(env, dict)
        home = env["HOME"]
        observed_home_exists = Path(home).is_dir()
        if os.name != "nt":
            observed_mode = stat.S_IMODE(os.stat(home).st_mode)
        return real_popen(args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(stdio_module.subprocess, "Popen", capturing_popen)
    workdir = tmp_path / "work"
    workdir.mkdir()
    weird = ("; rm -rf /", "$(touch pwned)", "| cat /etc/passwd", "a b")

    async def exercise() -> None:
        transport = StdioTransport(
            _stdio_integration(
                tmp_path,
                args=("-c", _FAKE_STDIO_SERVER, *weird),
                cwd=str(workdir),
            ),
            command_allowlist=frozenset({sys.executable}),
        )
        try:
            _assert_ok_outcome(await transport.call_tool("status", {}))
        finally:
            await transport.close()

    asyncio.run(exercise())
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    env = kwargs["env"]
    assert isinstance(env, dict)
    home = env["HOME"]
    assert home != str(server_home)
    assert home != os.environ.get("HOME")
    assert "PDA_SECRET_TEST" not in env
    assert "OPENAI_API_KEY" not in env
    for key in (
        "HOME",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "TMPDIR",
        "TEMP",
        "TMP",
    ):
        assert env[key] == home
    assert observed_home_exists is True
    if os.name != "nt":
        assert observed_mode == 0o700
        assert kwargs["start_new_session"] is True
    else:
        assert "start_new_session" not in kwargs
    assert not Path(home).exists()
    args = captured["args"]
    assert isinstance(args, list)
    assert args[0] == sys.executable
    assert args[1] == "-c"
    assert args[2] == _FAKE_STDIO_SERVER
    assert args[3:] == list(weird)


def test_stdio_transport_rejects_missing_or_symlink_cwd(tmp_path: Path) -> None:
    missing = tmp_path / "missing"
    with pytest.raises(ValueError, match="cwd_not_allowed"):
        StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd=str(missing),
            ),
            command_allowlist=frozenset({"python"}),
        )
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError, NotImplementedError:
        return
    with pytest.raises(ValueError, match="cwd_not_allowed"):
        StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd=str(link),
            ),
            command_allowlist=frozenset({"python"}),
        )


def test_stdio_transport_enforces_cwd_allowlist_roots(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    inside = allowed / "sub"
    inside.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(ValueError, match="cwd_not_allowed"):
        StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd=str(outside),
            ),
            command_allowlist=frozenset({"python"}),
            cwd_allowlist=frozenset({str(allowed)}),
        )
    transport = StdioTransport(
        _integration(
            kind=IntegrationKind.MCP_STDIO,
            command="python",
            endpoint=None,
            cwd=str(inside),
        ),
        command_allowlist=frozenset({"python"}),
        cwd_allowlist=frozenset({str(allowed)}),
    )
    assert transport.cwd == str(inside)


def test_build_transport_selects_adapter_by_kind_and_enforces_allowlist() -> None:
    http = _integration()
    transport = build_transport(
        http, command_allowlist=frozenset(), timeout=3.0, max_concurrency=2
    )
    assert isinstance(transport, StreamableHttpTransport)

    stdio = _integration(
        kind=IntegrationKind.MCP_STDIO, command="python", endpoint=None
    )
    stdio_transport = build_transport(
        stdio, command_allowlist=frozenset({"python"}), timeout=3.0
    )
    assert isinstance(stdio_transport, StdioTransport)
    with pytest.raises(ValueError, match="command_not_allowed"):
        build_transport(stdio, command_allowlist=frozenset())


def test_build_transport_forwards_ssrf_validator_and_allows_private_https() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "tools": [],
                    "ttlMs": 0,
                    "cacheScope": "private",
                },
            )

        blocked = build_transport(
            _integration(),
            command_allowlist=frozenset(),
            http_transport=httpx2.MockTransport(handler),
            validator=_mapped_validator({"mcp.example.test": {"169.254.169.254"}}),
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await blocked.list_tools()
        assert calls == []

        allowed = build_transport(
            _integration(endpoint="https://127.0.0.1/mcp"),
            command_allowlist=frozenset(),
            http_transport=httpx2.MockTransport(handler),
        )
        assert await allowed.list_tools() == []
        assert len(calls) == 2

        plaintext = build_transport(
            _integration(endpoint="http://127.0.0.1/mcp"),
            command_allowlist=frozenset(),
            http_transport=httpx2.MockTransport(handler),
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await plaintext.list_tools()
        assert len(calls) == 2

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://127.0.0.1/mcp",
        "https://10.0.0.1/mcp",
        "https://192.168.1.10/mcp",
        "https://100.64.0.1/mcp",
        "https://[::1]/mcp",
    ],
)
def test_http_transport_allows_literal_private_or_loopback_https_endpoints(
    endpoint: str,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        transport = StreamableHttpTransport(
            _integration(endpoint=endpoint),
            transport=httpx2.MockTransport(_ok_handler(calls)),
            timeout=5.0,
            validator=_public_validator(),
        )
        _assert_ok_outcome(await transport.call_tool("status", {}))
        assert len(calls) == 2

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "endpoint",
    [
        "https://169.254.169.254/mcp",
        "https://100.100.100.200/mcp",
        "https://[fd00:ec2::254]/mcp",
        "https://[fe80::1]/mcp",
        "https://0.0.0.0/mcp",
        "https://224.0.0.1/mcp",
        "https://240.0.0.1/mcp",
        "https://[2001:0000:4136:e378:8000:63bf:3fff:fdd2]/mcp",
        "https://metadata.google.internal/mcp",
    ],
)
def test_http_transport_rejects_literal_metadata_link_local_and_reserved_endpoints(
    endpoint: str,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        transport = StreamableHttpTransport(
            _integration(endpoint=endpoint),
            transport=httpx2.MockTransport(_ok_handler(calls)),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await transport.call_tool("status", {})
        assert calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "resolved_ip", ["127.0.0.1", "10.0.0.1", "192.168.1.10", "::1"]
)
def test_http_transport_allows_allowlisted_host_resolving_to_private_ip(
    resolved_ip: str,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(_ok_handler(calls)),
            timeout=5.0,
            validator=_mapped_validator({"mcp.example.test": {resolved_ip}}),
        )
        _assert_ok_outcome(await transport.call_tool("status", {}))
        assert len(calls) == 2

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "resolved_ip", ["169.254.169.254", "100.100.100.200", "fd00:ec2::254", "fe80::1"]
)
def test_http_transport_rejects_allowlisted_host_resolving_to_blocked_ip(
    resolved_ip: str,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(_ok_handler(calls)),
            timeout=5.0,
            validator=_mapped_validator({"mcp.example.test": {resolved_ip}}),
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await transport.call_tool("status", {})
        assert calls == []

    asyncio.run(exercise())


def test_http_transport_allows_private_oauth_token_url() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://192.168.1.50/oauth/token",
            oauth2_client_id="private-client-id",
        )
        transport = StreamableHttpTransport(
            integration,
            secret="private-client-secret",
            transport=httpx2.MockTransport(_oauth_handler(calls, "token")),
            validator=_mapped_validator({}),
            timeout=5.0,
        )
        _assert_ok_outcome(await transport.call_tool("status", {}))
        assert len(calls) == 3
        assert calls[1].headers["authorization"] == "Bearer token"
        assert calls[2].headers["authorization"] == "Bearer token"

    asyncio.run(exercise())


def test_http_transport_blocks_literal_metadata_oauth_token_url() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://169.254.169.254/oauth/token",
            oauth2_client_id="client-id",
        )
        transport = StreamableHttpTransport(
            integration,
            secret="client-secret",
            transport=httpx2.MockTransport(_oauth_handler(calls, "token")),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await transport.call_tool("status", {})
        assert calls == []

    asyncio.run(exercise())


def test_http_transport_allows_oauth_token_url_resolving_private() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://auth.example.test/oauth/token",
            oauth2_client_id="private-client",
        )
        transport = StreamableHttpTransport(
            integration,
            secret="private-client-secret",
            transport=httpx2.MockTransport(_oauth_handler(calls, "private-token")),
            timeout=5.0,
            validator=_mapped_validator({"auth.example.test": {"10.0.0.5"}}),
        )
        _assert_ok_outcome(await transport.call_tool("status", {}))
        assert len(calls) == 3
        assert calls[1].headers["authorization"] == "Bearer private-token"
        assert calls[2].headers["authorization"] == "Bearer private-token"

    asyncio.run(exercise())


def test_http_transport_blocks_oauth_token_url_resolving_metadata() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://auth.example.test/oauth/token",
            oauth2_client_id="client-id",
        )
        transport = StreamableHttpTransport(
            integration,
            secret="client-secret",
            transport=httpx2.MockTransport(_oauth_handler(calls, "token")),
            timeout=5.0,
            validator=_mapped_validator({"auth.example.test": {"169.254.169.254"}}),
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await transport.call_tool("status", {})
        assert calls == []

    asyncio.run(exercise())


def test_oauth_authorization_code_blocks_metadata_token_url() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        integration = _integration(
            auth_type="oauth2",
            oauth2_flow="authorization_code",
            oauth2_authorization_url="https://auth.example.test/authorize",
            oauth2_token_url="https://169.254.169.254/token",
            oauth2_client_id="client-id",
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await exchange_authorization_code(
                integration,
                code="code",
                redirect_uri="https://app.example.test/callback",
                code_verifier="verifier",
                client_secret=None,
                transport=httpx2.MockTransport(_oauth_handler(calls, "token")),
            )
        assert calls == []

    asyncio.run(exercise())


def test_oauth_authorization_code_allows_private_token_url() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        integration = _integration(
            auth_type="oauth2",
            oauth2_flow="authorization_code",
            oauth2_authorization_url="https://127.0.0.1/authorize",
            oauth2_token_url="https://127.0.0.1/token",
            oauth2_client_id="client-id",
        )
        tokens = await exchange_authorization_code(
            integration,
            code="code",
            redirect_uri="https://app.example.test/callback",
            code_verifier="verifier",
            client_secret=None,
            transport=httpx2.MockTransport(_oauth_handler(calls, "code-token")),
        )
        assert tokens["access_token"] == "code-token"
        refreshed = await refresh_authorization_code_token(
            integration,
            refresh_token="refresh-token",
            client_secret=None,
            transport=httpx2.MockTransport(_oauth_handler(calls, "code-token")),
        )
        assert refreshed["access_token"] == "code-token"
        assert len(calls) == 2

        plaintext = _integration(
            auth_type="oauth2",
            oauth2_flow="authorization_code",
            oauth2_authorization_url="http://127.0.0.1/authorize",
            oauth2_token_url="http://127.0.0.1/token",
            oauth2_client_id="client-id",
        )
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await exchange_authorization_code(
                plaintext,
                code="code",
                redirect_uri="https://app.example.test/callback",
                code_verifier="verifier",
                client_secret=None,
                transport=httpx2.MockTransport(_oauth_handler(calls, "code-token")),
            )
        assert len(calls) == 2

    asyncio.run(exercise())


def test_http_transport_pins_public_destination_and_disables_redirects_and_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pda_mcp.transports as transports_module

    pinned_calls: list[tuple[str, str, int]] = []
    client_options: list[dict[str, object]] = []
    calls: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        body = _request_body(request)
        if body.get("method") == "server/discover":
            return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
        return _jsonrpc_result(request, dict(_CALL_RESULT))

    class FakePinnedTransport(httpx2.MockTransport):
        def __init__(
            self, *, pinned_ip: str, host: str, port: int, **kwargs: object
        ) -> None:
            del kwargs
            pinned_calls.append((pinned_ip, host, port))
            super().__init__(handler)

    real_client = httpx2.AsyncClient

    def recording_client(*args: object, **kwargs: object) -> httpx2.AsyncClient:
        client_options.append(dict(kwargs))
        if kwargs.get("transport") is None:
            kwargs["transport"] = httpx2.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(transports_module, "PinnedTransport", FakePinnedTransport)
    monkeypatch.setattr(transports_module.httpx2, "AsyncClient", recording_client)

    async def exercise() -> None:
        transport = StreamableHttpTransport(
            _integration(endpoint="https://93.184.216.34/mcp")
        )
        _assert_ok_outcome(await transport.call_tool("status", {}))

    asyncio.run(exercise())
    assert pinned_calls == [
        ("93.184.216.34", "93.184.216.34", 443),
        ("93.184.216.34", "93.184.216.34", 443),
    ]
    assert len(calls) == 2
    assert client_options
    assert all(options.get("trust_env") is False for options in client_options)
    assert all(options.get("follow_redirects") is False for options in client_options)
    assert all(options.get("verify", True) is True for options in client_options)


def test_http_transport_forwards_all_validated_addresses_for_failover(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pda_mcp.transports as transports_module

    pinned_calls: list[tuple[str, tuple[str, ...], str, int]] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        body = _request_body(request)
        if body.get("method") == "server/discover":
            return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
        return _jsonrpc_result(request, dict(_CALL_RESULT))

    class FakePinnedTransport(httpx2.MockTransport):
        def __init__(
            self,
            *,
            pinned_ip: str,
            host: str,
            port: int,
            addresses: object = None,
            **kwargs: object,
        ) -> None:
            del kwargs
            pinned_calls.append((pinned_ip, tuple(addresses or ()), host, port))
            super().__init__(handler)

    real_client = httpx2.AsyncClient

    def recording_client(*args: object, **kwargs: object) -> httpx2.AsyncClient:
        if kwargs.get("transport") is None:
            kwargs["transport"] = httpx2.MockTransport(handler)
        return real_client(*args, **kwargs)

    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.35", "93.184.216.34"}

    monkeypatch.setattr(transports_module, "PinnedTransport", FakePinnedTransport)
    monkeypatch.setattr(transports_module.httpx2, "AsyncClient", recording_client)

    async def exercise() -> None:
        transport = StreamableHttpTransport(
            _integration(endpoint="https://mcp.example.test/mcp"),
            validator=SafeDestinationValidator(resolve_ips=resolve),
        )
        _assert_ok_outcome(await transport.call_tool("status", {}))

    asyncio.run(exercise())
    expected = (
        "93.184.216.34",
        ("93.184.216.34", "93.184.216.35"),
        "mcp.example.test",
        443,
    )
    assert pinned_calls == [expected, expected]


def test_oauth_token_request_pins_public_destination_and_disables_redirects_and_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pda_mcp.oauth as oauth_module

    pinned_calls: list[tuple[str, str, int]] = []
    client_options: list[dict[str, object]] = []
    calls: list[httpx2.Request] = []

    async def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return httpx2.Response(200, json={"access_token": "tok", "expires_in": 3600})

    class FakePinnedTransport(httpx2.MockTransport):
        def __init__(
            self, *, pinned_ip: str, host: str, port: int, **kwargs: object
        ) -> None:
            del kwargs
            pinned_calls.append((pinned_ip, host, port))
            super().__init__(handler)

    real_client = httpx2.AsyncClient

    def recording_client(*args: object, **kwargs: object) -> httpx2.AsyncClient:
        client_options.append(dict(kwargs))
        if kwargs.get("transport") is None:
            kwargs["transport"] = httpx2.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(oauth_module, "PinnedTransport", FakePinnedTransport)
    monkeypatch.setattr(oauth_module.httpx2, "AsyncClient", recording_client)

    integration = _integration(
        auth_type="oauth2",
        oauth2_flow="authorization_code",
        oauth2_authorization_url="https://93.184.216.34/authorize",
        oauth2_token_url="https://93.184.216.34/token",
        oauth2_client_id="client-id",
    )

    async def exercise() -> None:
        tokens = await exchange_authorization_code(
            integration,
            code="code",
            redirect_uri="https://app.example.test/callback",
            code_verifier="verifier",
            client_secret=None,
        )
        assert tokens["access_token"] == "tok"

    asyncio.run(exercise())
    assert pinned_calls == [("93.184.216.34", "93.184.216.34", 443)]
    assert len(calls) == 1
    assert client_options
    assert all(options.get("trust_env") is False for options in client_options)
    assert all(options.get("follow_redirects") is False for options in client_options)
    assert all(options.get("verify", True) is True for options in client_options)


def test_stdio_transport_stops_child_on_unexpected_read_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    process = _FakeProcess([])
    process.stdout = _FakeStdout([], error=ConnectionResetError("reset"))
    captured: dict[str, object] = {}

    def fake_popen(_args: object, **kwargs: object) -> _FakeProcess:
        captured["kwargs"] = kwargs
        return process

    monkeypatch.setattr(stdio_module.subprocess, "Popen", fake_popen)

    async def exercise() -> None:
        transport = StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd=str(tmp_path),
            ),
            command_allowlist=frozenset({"python"}),
        )
        with pytest.raises(TransportUnavailable, match="transport_unavailable"):
            await transport.call_tool("status", {})

    asyncio.run(exercise())
    assert process.killed is True
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    env = kwargs["env"]
    assert isinstance(env, dict)
    assert not Path(env["HOME"]).exists()


# --- MCP 2026-07-28 standard protocol (Issues #438, #439, #440, #441) ---


def test_http_latest_requests_use_jsonrpc_envelope_meta_headers_and_ids() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(_latest_handler(calls)),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert await transport.list_tools() == []
        schema: dict[str, object] = {
            "type": "object",
            "properties": {
                "query": {"type": "string", "x-mcp-header": "Query"},
                "limit": {"type": "integer", "x-mcp-header": "X-Limit"},
                "dry_run": {"type": "boolean", "x-mcp-header": "X-Dry-Run"},
                "nested": {
                    "type": "object",
                    "properties": {
                        "token": {
                            "type": "string",
                            "x-mcp-header": "X-Token",
                        }
                    },
                },
                "optional": {
                    "type": "string",
                    "x-mcp-header": "X-Optional",
                },
            },
        }
        arguments: dict[str, object] = {
            "query": "caf\u00e9",
            "limit": 5,
            "dry_run": False,
            "nested": {"token": "abc"},
            "ignored": "x",
        }
        _assert_ok_outcome(
            await transport.call_tool(
                "caf\u00e9 tool", arguments, tool_schema=schema
            )
        )
        bodies = [_request_body(request) for request in calls]
        assert [body["method"] for body in bodies] == [
            "server/discover",
            "tools/list",
            "tools/call",
        ]
        ids = [body["id"] for body in bodies]
        assert all(isinstance(item, int) and not isinstance(item, bool) for item in ids)
        assert ids == sorted(ids)
        assert len(set(ids)) == len(ids)
        for request, body in zip(calls, bodies, strict=True):
            assert body["jsonrpc"] == "2.0"
            params = body["params"]
            assert isinstance(params, dict)
            assert params["_meta"] == {
                META_PROTOCOL_VERSION: PROTOCOL_VERSION_LATEST,
                META_CLIENT_CAPABILITIES: {},
                META_CLIENT_INFO: {"name": "pda", "version": "1.0.0"},
            }
            headers = request.headers
            assert headers["content-type"] == "application/json"
            assert headers["accept"] == "application/json, text/event-stream"
            assert (
                headers[MCP_PROTOCOL_VERSION_HEADER.lower()]
                == PROTOCOL_VERSION_LATEST
            )
            assert (
                headers[MCP_METHOD_HEADER.lower()] == body["method"]
            )
            assert headers.get(MCP_SESSION_ID_HEADER.lower()) is None
            if body["method"] != "tools/call":
                assert headers.get(MCP_NAME_HEADER.lower()) is None
                assert not any(
                    key.lower().startswith(MCP_PARAM_PREFIX.lower())
                    for key in headers
                )
        call_request = calls[2]
        call_body = bodies[2]
        call_params = call_body["params"]
        assert isinstance(call_params, dict)
        assert call_params["name"] == "caf\u00e9 tool"
        assert call_params["arguments"] == arguments
        call_headers = call_request.headers
        assert (
            call_headers[MCP_NAME_HEADER.lower()]
            == encode_header_value("caf\u00e9 tool")
        )
        assert (
            call_headers[f"{MCP_PARAM_PREFIX}Query".lower()]
            == encode_header_value("caf\u00e9")
        )
        assert call_headers[f"{MCP_PARAM_PREFIX}X-Limit".lower()] == "5"
        assert call_headers[f"{MCP_PARAM_PREFIX}X-Dry-Run".lower()] == "false"
        assert call_headers[f"{MCP_PARAM_PREFIX}X-Token".lower()] == "abc"
        assert (
            call_headers.get(f"{MCP_PARAM_PREFIX}X-Optional".lower())
            is None
        )

    asyncio.run(exercise())


def test_http_jsonrpc_error_on_200_is_failure_and_hides_message(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            if method == "tools/list":
                return _jsonrpc_error(
                    request,
                    JSONRPC_METHOD_NOT_FOUND,
                    status=200,
                    message="secret-message",
                    data={"secret": "data"},
                )
            return _jsonrpc_error(
                request,
                JSONRPC_INVALID_PARAMS,
                status=200,
                message="secret-params",
            )

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with (
            caplog.at_level(logging.DEBUG),
            pytest.raises(TransportUnavailable) as excinfo,
        ):
            await transport.list_tools()
        error = excinfo.value
        assert error.code == "method_not_found"
        assert error.http_status == 200
        assert error.jsonrpc_code == JSONRPC_METHOD_NOT_FOUND
        assert "secret-message" not in str(error)
        assert "secret" not in caplog.text
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.call_tool("status", {})
        error = excinfo.value
        assert error.code == "invalid_params"
        assert error.http_status == 200
        assert error.jsonrpc_code == JSONRPC_INVALID_PARAMS
        assert "secret-params" not in str(error)
        assert len(
            [r for r in calls if _request_body(r).get("method") == "tools/call"]
        ) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("status", "code", "expected"),
    [
        (400, MCP_HEADER_MISMATCH, "header_mismatch"),
        (404, JSONRPC_METHOD_NOT_FOUND, "method_not_found"),
        (422, JSONRPC_INVALID_PARAMS, "invalid_params"),
        (500, -32603, "server_error"),
        (502, None, "transport_error"),
    ],
)
def test_http_error_status_maps_jsonrpc_code_and_hides_message(
    status: int, code: int | None, expected: str
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            if code is None:
                return httpx2.Response(
                    status,
                    content=b"not-json",
                    headers={"content-type": "text/plain"},
                )
            return _jsonrpc_error(
                request,
                code,
                status=status,
                message="secret-message",
                data={"secret": "data"},
            )

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.list_tools()
        error = excinfo.value
        assert error.code == expected
        assert error.http_status == status
        assert error.jsonrpc_code == code
        assert "secret-message" not in str(error)
        assert "secret" not in str(error)
        assert len(
            [r for r in calls if _request_body(r).get("method") == "tools/list"]
        ) == 1

    asyncio.run(exercise())


def test_http_result_type_missing_complete_unknown_and_input_required() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return _jsonrpc_result(
                    request,
                    {
                        "supportedVersions": [PROTOCOL_VERSION_LATEST],
                        "capabilities": {"tools": {}},
                    },
                )
            if method == "tools/list":
                return _jsonrpc_result(
                    request,
                    {
                        "tools": [
                            {
                                "name": "ping",
                                "inputSchema": {"type": "object"},
                            }
                        ]
                    },
                )
            if method == "tools/call":
                return _jsonrpc_result(
                    request,
                    {
                        "resultType": "input_required",
                        "inputRequests": {"secret": "raw"},
                        "requestState": "opaque-state",
                    },
                )
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert [tool["name"] for tool in await transport.list_tools()] == [
            "ping"
        ]
        with pytest.raises(MCPInputRequired) as excinfo:
            await transport.call_tool("ping", {})
        assert excinfo.value.has_input_requests is True
        assert excinfo.value.has_request_state is True
        assert "raw" not in str(excinfo.value)
        assert "opaque-state" not in str(excinfo.value)
        assert len(
            [r for r in calls if _request_body(r).get("method") == "tools/call"]
        ) == 1

        for bad_type in ("unknown", "input_required"):
            reset_transport_caches()
            calls.clear()

            async def bad_handler(
                request: httpx2.Request, result_type: str = bad_type
            ) -> httpx2.Response:
                calls.append(request)
                body = _request_body(request)
                method = body.get("method")
                if method == "server/discover":
                    return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
                return _jsonrpc_result(
                    request,
                    {
                        "resultType": result_type,
                        "tools": [],
                        "ttlMs": 0,
                        "cacheScope": "private",
                    },
                )

            bad_transport = StreamableHttpTransport(
                _integration(),
                transport=httpx2.MockTransport(bad_handler),
                validator=_public_validator(),
                timeout=5.0,
            )
            with pytest.raises(
                TransportUnavailable, match="transport_invalid_response"
            ):
                await bad_transport.list_tools()

    asyncio.run(exercise())


def test_http_call_tool_result_outcome_fields_and_is_error() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "content": [{"type": "text", "text": "failed"}],
                    "structuredContent": {"reason": "denied"},
                    "isError": True,
                },
            )

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        outcome = await transport.call_tool("status", {})
        assert isinstance(outcome, MCPToolCallOutcome)
        assert outcome.is_error is True
        assert outcome.has_structured_content is True
        assert outcome.structured_content == {"reason": "denied"}
        assert outcome.content == ({"type": "text", "text": "failed"},)
        assert len(
            [r for r in calls if _request_body(r).get("method") == "tools/call"]
        ) == 1

    asyncio.run(exercise())


def test_http_sse_response_parses_events_and_closes_stream_after_match() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        closed: list[bool] = []
        yielded: list[int] = []

        class SSEStream(httpx2.AsyncByteStream):
            def __init__(self, chunks: list[bytes]) -> None:
                self._chunks = list(chunks)

            async def __aiter__(self):
                for chunk in self._chunks:
                    yielded.append(len(chunk))
                    yield chunk

            async def aclose(self) -> None:
                closed.append(True)

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            request_id = body["id"]
            chunks = [
                b": keep-alive\n\n",
                b'data: {"jsonrpc":"2.0","method":"notifications/progress","params":{"progress":1}}\n\n',
                (
                    f'data: {{"jsonrpc":"2.0","id":{request_id},"method":"roots/list"}}\n\n'
                ).encode(),
                (
                    f'data: {{"jsonrpc":"2.0","id":{request_id + 1000},"result":{{"resultType":"complete","tools":[{{"name":"stale","inputSchema":{{"type":"object"}}}}],"ttlMs":0,"cacheScope":"private"}}}}\n\n'
                ).encode(),
                (
                    f'data: {{"jsonrpc":"2.0","id":{request_id},"result":{{"resultType":"complete","tools":[{{"name":"ping","inputSchema":{{"type":"object"}}}}],"ttlMs":0,"cacheScope":"private"}}}}\n\n'
                ).encode()[:40],
                (
                    f'data: {{"jsonrpc":"2.0","id":{request_id},"result":{{"resultType":"complete","tools":[{{"name":"ping","inputSchema":{{"type":"object"}}}}],"ttlMs":0,"cacheScope":"private"}}}}\n\n'
                ).encode()[40:],
                b'data: {"jsonrpc":"2.0","id":1,"result":{"resultType":"complete","tools":[]}}\n\n',
            ]
            return httpx2.Response(
                200,
                stream=SSEStream(chunks),
                headers={"content-type": "text/event-stream; charset=utf-8"},
            )

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        tools = await transport.list_tools()
        assert [tool["name"] for tool in tools] == ["ping"]
        assert closed == [True]
        assert yielded
        assert len(calls) == 2

    asyncio.run(exercise())


def test_http_sse_without_matching_response_fails_and_closes_stream() -> None:
    async def exercise() -> None:
        closed: list[bool] = []

        class SSEStream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                yield b": keep-alive\n\n"
                yield b'data: {"jsonrpc":"2.0","method":"notifications/progress","params":{}}\n\n'
                yield b'data: {"jsonrpc":"2.0","id":999,"result":{"resultType":"complete","tools":[]}}\n\n'

            async def aclose(self) -> None:
                closed.append(True)

        async def handler(request: httpx2.Request) -> httpx2.Response:
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return httpx2.Response(
                200,
                stream=SSEStream(),
                headers={"content-type": "text/event-stream"},
            )

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.list_tools()
        assert excinfo.value.code == "transport_invalid_response"
        assert excinfo.value.http_status == 200
        assert closed == [True]

    asyncio.run(exercise())


def test_http_sse_matching_error_maps_code_and_enforces_limit_and_timeout() -> None:
    async def exercise() -> None:
        closed: list[bool] = []

        class ErrorStream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                yield b'data: {"jsonrpc":"2.0","id":__ID__,"error":{"code":-32603,"message":"secret"}}\n\n'

            async def aclose(self) -> None:
                closed.append(True)

        async def error_handler(request: httpx2.Request) -> httpx2.Response:
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            request_id = body["id"]

            class BoundErrorStream(httpx2.AsyncByteStream):
                async def __aiter__(self):
                    yield (
                        f'data: {{"jsonrpc":"2.0","id":{request_id},"error":{{"code":-32603,"message":"secret"}}}}\n\n'
                    ).encode()

                async def aclose(self) -> None:
                    closed.append(True)

            return httpx2.Response(
                200,
                stream=BoundErrorStream(),
                headers={"content-type": "text/event-stream"},
            )

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(error_handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.list_tools()
        assert excinfo.value.code == "server_error"
        assert excinfo.value.http_status == 200
        assert excinfo.value.jsonrpc_code == -32603
        assert "secret" not in str(excinfo.value)
        assert closed == [True]

        reset_transport_caches()

        class HugeStream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                yield b": " + b"x" * 1024 + b"\n\n"

            async def aclose(self) -> None:
                return None

        async def huge_handler(request: httpx2.Request) -> httpx2.Response:
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return httpx2.Response(
                200,
                stream=HugeStream(),
                headers={"content-type": "text/event-stream"},
            )

        huge = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(huge_handler),
            validator=_public_validator(),
            timeout=5.0,
            max_response_bytes=512,
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await huge.list_tools()

        reset_transport_caches()

        class StallingStream(httpx2.AsyncByteStream):
            async def __aiter__(self):
                yield b": keep-alive\n\n"
                await asyncio.sleep(10)

            async def aclose(self) -> None:
                return None

        async def stalling_handler(
            request: httpx2.Request,
        ) -> httpx2.Response:
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return httpx2.Response(
                200,
                stream=StallingStream(),
                headers={"content-type": "text/event-stream"},
            )

        stalled = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(stalling_handler),
            validator=_public_validator(),
            timeout=0.05,
        )
        with pytest.raises(TransportTimeout):
            await stalled.list_tools()

    asyncio.run(exercise())


def test_http_oauth2_client_credentials_refreshes_token_once_on_401() -> None:
    async def exercise() -> None:
        requests: list[httpx2.Request] = []
        tokens: list[str] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            requests.append(request)
            if str(request.url) == "https://auth.example.test/oauth/token":
                token = f"token-{len(tokens) + 1}"
                tokens.append(token)
                return httpx2.Response(
                    200,
                    json={"access_token": token, "expires_in": 3600},
                )
            body = _request_body(request)
            if request.headers.get("authorization") != "Bearer token-2":
                return httpx2.Response(
                    401,
                    json={
                        "jsonrpc": "2.0",
                        "id": body.get("id"),
                        "error": {"code": -32600, "message": "unauthorized"},
                    },
                )
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(request, dict(_CALL_RESULT))

        integration = _integration(
            auth_type="oauth2",
            oauth2_token_url="https://auth.example.test/oauth/token",
            oauth2_client_id="client-id",
        )
        transport = StreamableHttpTransport(
            integration,
            secret="client-secret",
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        _assert_ok_outcome(await transport.call_tool("status", {}))
        assert tokens == ["token-1", "token-2"]
        endpoint_requests = [
            request
            for request in requests
            if str(request.url) != "https://auth.example.test/oauth/token"
        ]
        assert len(endpoint_requests) == 3
        assert (
            endpoint_requests[0].headers["authorization"]
            == "Bearer token-1"
        )
        assert (
            endpoint_requests[1].headers["authorization"]
            == "Bearer token-2"
        )
        assert _request_body(endpoint_requests[0])["id"] != (
            _request_body(endpoint_requests[1])["id"]
        )

        reset_transport_caches()
        requests.clear()
        tokens.clear()

        async def always_401(request: httpx2.Request) -> httpx2.Response:
            requests.append(request)
            if str(request.url) == "https://auth.example.test/oauth/token":
                token = f"token-{len(tokens) + 1}"
                tokens.append(token)
                return httpx2.Response(
                    200,
                    json={"access_token": token, "expires_in": 3600},
                )
            return httpx2.Response(401, content=b"")

        failing = StreamableHttpTransport(
            integration,
            secret="client-secret",
            transport=httpx2.MockTransport(always_401),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable) as excinfo:
            await failing.call_tool("status", {})
        assert excinfo.value.http_status == 401
        assert tokens == ["token-1", "token-2"]
        endpoint_requests = [
            request
            for request in requests
            if str(request.url) != "https://auth.example.test/oauth/token"
        ]
        assert len(endpoint_requests) == 2

    asyncio.run(exercise())


def test_http_discover_32022_retries_latest_with_new_id() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                discover_calls = [
                    r
                    for r in calls
                    if _request_body(r).get("method") == "server/discover"
                ]
                if len(discover_calls) == 1:
                    return _jsonrpc_error(
                        request,
                        MCP_UNSUPPORTED_PROTOCOL_VERSION,
                        status=400,
                        data={
                            "supported": [PROTOCOL_VERSION_LATEST],
                            "requested": PROTOCOL_VERSION_LATEST,
                        },
                    )
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "tools": [],
                    "ttlMs": 0,
                    "cacheScope": "private",
                },
            )

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert await transport.list_tools() == []
        discover_requests = [
            request
            for request in calls
            if _request_body(request).get("method") == "server/discover"
        ]
        assert len(discover_requests) == 2
        first_id = _request_body(discover_requests[0])["id"]
        second_id = _request_body(discover_requests[1])["id"]
        assert isinstance(first_id, int)
        assert isinstance(second_id, int)
        assert second_id > first_id
        tools_request = next(
            request
            for request in calls
            if _request_body(request).get("method") == "tools/list"
        )
        assert (
            tools_request.headers[MCP_PROTOCOL_VERSION_HEADER.lower()]
            == PROTOCOL_VERSION_LATEST
        )

    asyncio.run(exercise())


def test_http_discover_32022_with_legacy_supported_falls_back_to_legacy_handshake() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return _jsonrpc_error(
                    request,
                    MCP_UNSUPPORTED_PROTOCOL_VERSION,
                    status=400,
                    data={"supported": [PROTOCOL_VERSION_LEGACY]},
                )
            if method == "initialize":
                return _jsonrpc_result(
                    request,
                    {
                        **_LEGACY_INITIALIZE,
                        "protocolVersion": PROTOCOL_VERSION_LEGACY_ALT,
                    },
                    headers={MCP_SESSION_ID_HEADER: "session-1"},
                )
            if method == "notifications/initialized":
                return httpx2.Response(202, content=b"")
            if method == "tools/list":
                return _jsonrpc_result(
                    request,
                    {
                        "tools": [
                            {
                                "name": "legacy",
                                "inputSchema": {"type": "object"},
                            }
                        ]
                    },
                )
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        tools = await transport.list_tools()
        assert [tool["name"] for tool in tools] == ["legacy"]
        methods = [_request_body(request).get("method") for request in calls]
        assert methods == [
            "server/discover",
            "initialize",
            "notifications/initialized",
            "tools/list",
        ]
        initialize_request = calls[1]
        initialize_body = _request_body(initialize_request)
        assert initialize_body["jsonrpc"] == "2.0"
        assert "id" in initialize_body
        init_params = initialize_body["params"]
        assert isinstance(init_params, dict)
        assert init_params["protocolVersion"] == PROTOCOL_VERSION_LEGACY
        assert "_meta" not in init_params
        assert initialize_request.headers.get(
            MCP_PROTOCOL_VERSION_HEADER.lower()
        ) is None
        assert initialize_request.headers.get(
            MCP_METHOD_HEADER.lower()
        ) is None
        assert initialize_request.headers.get(
            MCP_NAME_HEADER.lower()
        ) is None
        initialized_request = calls[2]
        initialized_body = _request_body(initialized_request)
        assert "id" not in initialized_body
        assert initialized_body == {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        }
        assert (
            initialized_request.headers[
                MCP_PROTOCOL_VERSION_HEADER.lower()
            ]
            == PROTOCOL_VERSION_LEGACY_ALT
        )
        assert (
            initialized_request.headers[MCP_SESSION_ID_HEADER.lower()]
            == "session-1"
        )
        tools_request = calls[3]
        tools_body = _request_body(tools_request)
        tools_params = tools_body["params"]
        assert isinstance(tools_params, dict)
        assert "_meta" not in tools_params
        assert (
            tools_request.headers[MCP_PROTOCOL_VERSION_HEADER.lower()]
            == PROTOCOL_VERSION_LEGACY_ALT
        )
        assert (
            tools_request.headers[MCP_SESSION_ID_HEADER.lower()]
            == "session-1"
        )
        assert tools_request.headers.get(MCP_METHOD_HEADER.lower()) is None
        assert tools_request.headers.get(MCP_NAME_HEADER.lower()) is None

    asyncio.run(exercise())


def test_http_discover_32022_without_compatible_versions_fails() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            return _jsonrpc_error(
                request,
                MCP_UNSUPPORTED_PROTOCOL_VERSION,
                status=400,
                data={"supported": [PROTOCOL_VERSION_DEPRECATED_SSE]},
            )

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.list_tools()
        assert excinfo.value.code == "unsupported_protocol_version"
        assert excinfo.value.http_status == 400
        assert excinfo.value.jsonrpc_code == MCP_UNSUPPORTED_PROTOCOL_VERSION
        assert [
            _request_body(request).get("method") for request in calls
        ] == ["server/discover"]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (MCP_HEADER_MISMATCH, "header_mismatch"),
        (
            MCP_MISSING_REQUIRED_CLIENT_CAPABILITY,
            "missing_client_capability",
        ),
    ],
)
def test_http_discover_recognized_latest_errors_do_not_fallback(
    code: int, expected: str
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            return _jsonrpc_error(
                request,
                code,
                status=400,
                message="secret-message",
            )

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.list_tools()
        assert excinfo.value.code == expected
        assert excinfo.value.http_status == 400
        assert excinfo.value.jsonrpc_code == code
        assert "secret-message" not in str(excinfo.value)
        assert all(
            _request_body(request).get("method") != "initialize"
            for request in calls
        )

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "discover_case",
    [
        "400_empty",
        "404_text",
        "405_empty",
        "200_empty",
        "200_non_json",
        "200_other_error",
        "200_malformed",
    ],
)
def test_http_discover_non_latest_responses_fall_back_to_legacy(
    discover_case: str,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                if discover_case == "400_empty":
                    return httpx2.Response(400, content=b"")
                if discover_case == "404_text":
                    return httpx2.Response(
                        404,
                        content=b"not found",
                        headers={"content-type": "text/plain"},
                    )
                if discover_case == "405_empty":
                    return httpx2.Response(405, content=b"")
                if discover_case == "200_empty":
                    return httpx2.Response(
                        200,
                        content=b"",
                        headers={"content-type": "application/json"},
                    )
                if discover_case == "200_non_json":
                    return httpx2.Response(
                        200,
                        content=b"<html>legacy</html>",
                        headers={"content-type": "text/html"},
                    )
                if discover_case == "200_other_error":
                    return _jsonrpc_error(
                        request,
                        JSONRPC_METHOD_NOT_FOUND,
                        status=200,
                    )
                return _jsonrpc_result(
                    request,
                    {
                        "resultType": "complete",
                        "supportedVersions": "bad",
                        "capabilities": {},
                    },
                )
            if method == "initialize":
                return _jsonrpc_result(request, dict(_LEGACY_INITIALIZE))
            if method == "notifications/initialized":
                return httpx2.Response(202, content=b"")
            if method == "tools/list":
                return _jsonrpc_result(request, {"tools": []})
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert await transport.list_tools() == []
        assert [
            _request_body(request).get("method") for request in calls
        ] == [
            "server/discover",
            "initialize",
            "notifications/initialized",
            "tools/list",
        ]

    asyncio.run(exercise())


@pytest.mark.parametrize("status", [401, 403])
def test_http_discover_auth_errors_are_not_era_evidence(status: int) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            return httpx2.Response(
                status,
                json={
                    "jsonrpc": "2.0",
                    "id": body.get("id"),
                    "error": {"code": -32600, "message": "auth"},
                },
            )

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.list_tools()
        assert excinfo.value.http_status == status
        assert [
            _request_body(request).get("method") for request in calls
        ] == ["server/discover"]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("init_kind", "expected_code"),
    [
        ("version_2024", "legacy_http_sse_unsupported"),
        ("http_404", "http_not_found"),
        ("http_405", "http_method_not_allowed"),
        ("text_html", "legacy_http_sse_unsupported"),
        ("invalid_json", "legacy_http_sse_unsupported"),
        ("version_unknown", "unsupported_protocol_version"),
    ],
)
def test_http_legacy_initialize_rejects_deprecated_or_unknown_versions(
    init_kind: str, expected_code: str
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            assert request.method == "POST"
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return httpx2.Response(404, content=b"")
            if method == "initialize":
                if init_kind == "version_2024":
                    return _jsonrpc_result(
                        request,
                        {
                            **_LEGACY_INITIALIZE,
                            "protocolVersion": PROTOCOL_VERSION_DEPRECATED_SSE,
                        },
                    )
                if init_kind == "http_404":
                    return httpx2.Response(404, content=b"")
                if init_kind == "http_405":
                    return httpx2.Response(405, content=b"")
                if init_kind == "text_html":
                    return httpx2.Response(
                        200,
                        content=b"<html>legacy sse</html>",
                        headers={"content-type": "text/html"},
                    )
                if init_kind == "invalid_json":
                    return httpx2.Response(
                        200,
                        content=b"not-json",
                        headers={"content-type": "application/json"},
                    )
                return _jsonrpc_result(
                    request,
                    {
                        **_LEGACY_INITIALIZE,
                        "protocolVersion": "1999-01-01",
                    },
                )
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.list_tools()
        assert excinfo.value.code == expected_code
        assert all(
            _request_body(request).get("method")
            != "notifications/initialized"
            for request in calls
        )
        assert [request.method for request in calls] == ["POST", "POST"]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("status", "content"),
    [(200, b""), (202, b"body")],
)
def test_http_legacy_initialized_requires_202_empty_body(
    status: int, content: bytes
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return httpx2.Response(404, content=b"")
            if method == "initialize":
                return _jsonrpc_result(
                    request,
                    dict(_LEGACY_INITIALIZE),
                    headers={MCP_SESSION_ID_HEADER: "session-1"},
                )
            if method == "notifications/initialized":
                return httpx2.Response(status, content=content)
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(
            TransportUnavailable, match="transport_invalid_response"
        ):
            await transport.list_tools()
        initialized_request = calls[2]
        initialized_body = _request_body(initialized_request)
        assert "id" not in initialized_body
        assert initialized_body["method"] == "notifications/initialized"

    asyncio.run(exercise())


def test_http_header_mismatch_refreshes_tools_list_and_retries_once() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        new_tool: dict[str, object] = {
            "name": "search",
            "description": "search",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "x-mcp-header": "Query"}
                },
            },
        }

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            if method == "tools/list":
                list_calls = [
                    r
                    for r in calls
                    if _request_body(r).get("method") == "tools/list"
                ]
                if len(list_calls) == 1:
                    return _jsonrpc_result(
                        request,
                        {
                            "resultType": "complete",
                            "tools": [
                                {
                                    "name": "search",
                                    "inputSchema": {"type": "object"},
                                }
                            ],
                            "ttlMs": 60000,
                            "cacheScope": "private",
                        },
                    )
                return _jsonrpc_result(
                    request,
                    {
                        "resultType": "complete",
                        "tools": [new_tool],
                        "ttlMs": 60000,
                        "cacheScope": "private",
                    },
                )
            if method == "tools/call":
                call_calls = [
                    r
                    for r in calls
                    if _request_body(r).get("method") == "tools/call"
                ]
                if len(call_calls) == 1:
                    return _jsonrpc_error(
                        request,
                        MCP_HEADER_MISMATCH,
                        status=400,
                        message="secret-message",
                    )
                assert (
                    request.headers[f"{MCP_PARAM_PREFIX}Query".lower()]
                    == encode_header_value("caf\u00e9")
                )
                assert _request_body(request)["id"] != (
                    _request_body(call_calls[0])["id"]
                )
                return _jsonrpc_result(request, dict(_CALL_RESULT))
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        first_tools = await transport.list_tools()
        assert first_tools[0]["inputSchema"] == {"type": "object"}
        _assert_ok_outcome(
            await transport.call_tool("search", {"query": "caf\u00e9"})
        )
        assert [
            _request_body(request).get("method") for request in calls
        ] == [
            "server/discover",
            "tools/list",
            "tools/call",
            "tools/list",
            "tools/call",
        ]
        refreshed = await transport.list_tools()
        schema = refreshed[0]["inputSchema"]
        assert isinstance(schema, dict)
        properties = schema["properties"]
        assert isinstance(properties, dict)
        assert properties["query"]["x-mcp-header"] == "Query"
        assert len(calls) == 5

    asyncio.run(exercise())


@pytest.mark.parametrize("mode", ["missing_tool", "still_mismatch"])
def test_http_header_mismatch_missing_tool_or_repeated_mismatch_raises(
    mode: str,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            if method == "tools/list":
                tools = (
                    []
                    if mode == "missing_tool"
                    else [
                        {
                            "name": "search",
                            "inputSchema": {
                                "type": "object",
                                "properties": {
                                    "query": {
                                        "type": "string",
                                        "x-mcp-header": "Query",
                                    }
                                },
                            },
                        }
                    ]
                )
                return _jsonrpc_result(
                    request,
                    {
                        "resultType": "complete",
                        "tools": tools,
                        "ttlMs": 0,
                        "cacheScope": "private",
                    },
                )
            if method == "tools/call":
                return _jsonrpc_error(
                    request,
                    MCP_HEADER_MISMATCH,
                    status=400,
                    message="secret-message",
                )
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.call_tool("search", {"query": "x"})
        assert excinfo.value.code == "header_mismatch"
        assert excinfo.value.http_status == 400
        assert excinfo.value.jsonrpc_code == MCP_HEADER_MISMATCH
        assert "secret-message" not in str(excinfo.value)
        call_requests = [
            r
            for r in calls
            if _request_body(r).get("method") == "tools/call"
        ]
        assert len(call_requests) == (1 if mode == "missing_tool" else 2)

    asyncio.run(exercise())


def test_http_tools_list_pagination_handles_empty_string_cursor() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            params = body.get("params")
            assert isinstance(params, dict)
            if "cursor" not in params:
                return _jsonrpc_result(
                    request,
                    {
                        "resultType": "complete",
                        "tools": [
                            {
                                "name": "a",
                                "inputSchema": {"type": "object"},
                            }
                        ],
                        "nextCursor": "",
                        "ttlMs": 0,
                        "cacheScope": "private",
                    },
                )
            if params["cursor"] == "":
                return _jsonrpc_result(
                    request,
                    {
                        "resultType": "complete",
                        "tools": [
                            {
                                "name": "b",
                                "inputSchema": {"type": "object"},
                            }
                        ],
                        "nextCursor": "page-2",
                        "ttlMs": 0,
                        "cacheScope": "private",
                    },
                )
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "tools": [
                        {"name": "c", "inputSchema": {"type": "object"}}
                    ],
                    "ttlMs": 0,
                    "cacheScope": "private",
                },
            )

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        tools = await transport.list_tools()
        assert [tool["name"] for tool in tools] == ["a", "b", "c"]
        tool_list_requests = [
            request
            for request in calls
            if _request_body(request).get("method") == "tools/list"
        ]
        assert len(tool_list_requests) == 3
        params_list = [
            _request_body(request)["params"]
            for request in tool_list_requests
        ]
        assert all(isinstance(params, dict) for params in params_list)
        assert "cursor" not in params_list[0]
        assert params_list[1]["cursor"] == ""
        assert params_list[2]["cursor"] == "page-2"

    asyncio.run(exercise())


def test_http_tools_list_enforces_page_count_tool_count_and_total_bytes() -> None:
    async def exercise() -> None:
        page_calls: list[httpx2.Request] = []

        async def page_handler(request: httpx2.Request) -> httpx2.Response:
            page_calls.append(request)
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "tools": [],
                    "nextCursor": "again",
                    "ttlMs": 0,
                    "cacheScope": "private",
                },
            )

        pages = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(page_handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(
            TransportUnavailable, match="tools_list_limit_exceeded"
        ):
            await pages.list_tools()
        assert len(
            [
                r
                for r in page_calls
                if _request_body(r).get("method") == "tools/list"
            ]
        ) == MAX_TOOLS_LIST_PAGES

        reset_transport_caches()
        count_calls: list[httpx2.Request] = []

        async def count_handler(request: httpx2.Request) -> httpx2.Response:
            count_calls.append(request)
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "tools": [
                        {"name": f"t{index}", "inputSchema": {"type": "object"}}
                        for index in range(MAX_TOOLS_COUNT + 1)
                    ],
                    "ttlMs": 0,
                    "cacheScope": "private",
                },
            )

        count = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(count_handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        with pytest.raises(
            TransportUnavailable, match="tools_list_limit_exceeded"
        ):
            await count.list_tools()

        reset_transport_caches()
        size_calls: list[httpx2.Request] = []

        async def size_handler(request: httpx2.Request) -> httpx2.Response:
            size_calls.append(request)
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "tools": [
                        {
                            "name": "big",
                            "description": "x" * 250,
                            "inputSchema": {"type": "object"},
                        }
                    ],
                    "nextCursor": "again",
                    "ttlMs": 0,
                    "cacheScope": "private",
                },
            )

        size = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(size_handler),
            validator=_public_validator(),
            timeout=5.0,
            max_response_bytes=600,
        )
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await size.list_tools()

    asyncio.run(exercise())


def test_http_tools_list_excludes_invalid_x_mcp_header_tools(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        tools: list[dict[str, object]] = [
            {
                "name": "good",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "q": {"type": "string", "x-mcp-header": "Query"}
                    },
                },
            },
            {
                "name": "bad-name",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "q": {"type": "string", "x-mcp-header": "Bad Name"}
                    },
                },
            },
            {
                "name": "bad-location",
                "inputSchema": {
                    "type": "array",
                    "items": {"type": "string", "x-mcp-header": "X-Item"},
                },
            },
            {"name": "good2", "inputSchema": {"type": "object"}},
        ]
        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(
                _latest_handler(calls, tools=tools)
            ),
            validator=_public_validator(),
            timeout=5.0,
        )
        with caplog.at_level(logging.WARNING):
            result = await transport.list_tools()
        assert [tool["name"] for tool in result] == ["good", "good2"]
        assert "invalid_header_name" in caplog.text
        assert "invalid_header_location" in caplog.text
        assert "Bad Name" not in caplog.text
        assert "bad-name" not in caplog.text

    asyncio.run(exercise())


def test_http_tools_list_cache_respects_ttl_bypass_and_auth_context() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "tools": [
                        {"name": "cached", "inputSchema": {"type": "object"}}
                    ],
                    "ttlMs": 60000,
                    "cacheScope": "private",
                },
            )

        integration = _integration()
        first = StreamableHttpTransport(
            integration,
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert [t["name"] for t in await first.list_tools()] == ["cached"]
        assert len(calls) == 2
        second = StreamableHttpTransport(
            integration,
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert [t["name"] for t in await second.list_tools()] == ["cached"]
        assert len(calls) == 2
        assert [
            t["name"] for t in await second.list_tools(bypass_cache=True)
        ] == ["cached"]
        assert len(calls) == 3
        assert [t["name"] for t in await second.list_tools()] == ["cached"]
        assert len(calls) == 3
        other = StreamableHttpTransport(
            _integration(auth_type="bearer"),
            secret="other-secret",
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert [t["name"] for t in await other.list_tools()] == ["cached"]
        assert len(calls) == 5
        assert len(
            [r for r in calls if _request_body(r).get("method") == "tools/list"]
        ) == 3

    asyncio.run(exercise())


def test_http_tools_list_zero_ttl_and_page_level_cache_are_independent() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def zero_handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "tools": [
                        {"name": "fresh", "inputSchema": {"type": "object"}}
                    ],
                    "ttlMs": 0,
                    "cacheScope": "private",
                },
            )

        zero = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(zero_handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        await zero.list_tools()
        await zero.list_tools()
        assert len(
            [r for r in calls if _request_body(r).get("method") == "tools/list"]
        ) == 2

        reset_transport_caches()
        page_calls: list[httpx2.Request] = []

        async def page_handler(request: httpx2.Request) -> httpx2.Response:
            page_calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            params = body.get("params")
            assert isinstance(params, dict)
            if "cursor" not in params:
                return _jsonrpc_result(
                    request,
                    {
                        "resultType": "complete",
                        "tools": [
                            {"name": "a", "inputSchema": {"type": "object"}}
                        ],
                        "nextCursor": "p2",
                        "ttlMs": 60000,
                        "cacheScope": "private",
                    },
                )
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "tools": [
                        {"name": "b", "inputSchema": {"type": "object"}}
                    ],
                    "ttlMs": 0,
                    "cacheScope": "private",
                },
            )

        paged = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(page_handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert [t["name"] for t in await paged.list_tools()] == ["a", "b"]
        assert [t["name"] for t in await paged.list_tools()] == ["a", "b"]
        tool_requests = [
            r
            for r in page_calls
            if _request_body(r).get("method") == "tools/list"
        ]
        assert len(tool_requests) == 3
        cursors = []
        for request in tool_requests:
            params = _request_body(request)["params"]
            assert isinstance(params, dict)
            cursors.append(params.get("cursor"))
        assert cursors == [None, "p2", "p2"]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (404, None),
        (404, JSONRPC_METHOD_NOT_FOUND),
        (200, JSONRPC_METHOD_NOT_FOUND),
        (200, -32000),
    ],
)
def test_http_widgets_list_unsupported_returns_empty_silently(
    status: int, code: int | None
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            if method == "widgets/list":
                if code is None:
                    return httpx2.Response(status, content=b"")
                return _jsonrpc_error(request, code, status=status)
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert await transport.list_widgets() == []

    asyncio.run(exercise())


def test_http_widgets_list_returns_widgets_and_maps_other_errors() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            if method == "widgets/list":
                if len(
                    [
                        r
                        for r in calls
                        if _request_body(r).get("method") == "widgets/list"
                    ]
                ) == 1:
                    return _jsonrpc_result(
                        request,
                        {
                            "resultType": "complete",
                            "widgets": [
                                {"widget_id": "card", "mode": "template"}
                            ],
                        },
                    )
                return _jsonrpc_error(
                    request, -32603, status=200, message="secret"
                )
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert await transport.list_widgets() == [
            {"widget_id": "card", "mode": "template"}
        ]
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.list_widgets()
        assert excinfo.value.code == "server_error"
        assert "secret" not in str(excinfo.value)

    asyncio.run(exercise())


def test_http_era_cache_is_keyed_by_endpoint_and_auth_and_reset_clears_caches() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            if body.get("method") == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            return _jsonrpc_result(
                request,
                {
                    "resultType": "complete",
                    "tools": [],
                    "ttlMs": 0,
                    "cacheScope": "private",
                },
            )

        def discover_count() -> int:
            return sum(
                1
                for request in calls
                if _request_body(request).get("method") == "server/discover"
            )

        first = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        await first.list_tools()
        assert discover_count() == 1
        same_key = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        await same_key.list_tools()
        assert discover_count() == 1
        same_origin = StreamableHttpTransport(
            _integration(endpoint="https://mcp.example.test/other"),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        await same_origin.list_tools()
        assert discover_count() == 2
        other_auth = StreamableHttpTransport(
            _integration(auth_type="bearer"),
            secret="other-secret",
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        await other_auth.list_tools()
        assert discover_count() == 3
        different_origin = StreamableHttpTransport(
            _integration(endpoint="https://mcp2.example.test/mcp"),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        await different_origin.list_tools()
        assert discover_count() == 4
        reset_transport_caches()
        await first.list_tools()
        assert discover_count() == 5

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "failure",
    ["invalid_json", "content_type", "bare_400", "bare_404", "bare_405"],
)
def test_http_cached_era_recovery_rediscovers_once_for_tools_list(
    failure: str,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        phase = {"value": "latest"}

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if phase["value"] == "latest":
                if method == "server/discover":
                    return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
                if method == "tools/list":
                    return _jsonrpc_result(
                        request,
                        {
                            "resultType": "complete",
                            "tools": [
                                {
                                    "name": "latest-tool",
                                    "inputSchema": {"type": "object"},
                                }
                            ],
                            "ttlMs": 0,
                            "cacheScope": "private",
                        },
                    )
            params = body.get("params")
            if (
                method == "tools/list"
                and phase["value"] == "broken"
                and isinstance(params, dict)
                and "_meta" in params
            ):
                if failure == "invalid_json":
                    return httpx2.Response(
                        200,
                        content=b"not-json",
                        headers={"content-type": "application/json"},
                    )
                if failure == "content_type":
                    return httpx2.Response(
                        200,
                        content=b"{}",
                        headers={"content-type": "text/plain"},
                    )
                status = int(failure.split("_")[1])
                return httpx2.Response(status, content=b"")
            if method == "server/discover":
                return httpx2.Response(404, content=b"")
            if method == "initialize":
                return _jsonrpc_result(request, dict(_LEGACY_INITIALIZE))
            if method == "notifications/initialized":
                return httpx2.Response(202, content=b"")
            if method == "tools/list":
                return _jsonrpc_result(
                    request,
                    {
                        "tools": [
                            {
                                "name": "legacy-tool",
                                "inputSchema": {"type": "object"},
                            }
                        ]
                    },
                )
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert [
            tool["name"] for tool in await transport.list_tools()
        ] == ["latest-tool"]
        phase["value"] = "broken"
        assert [
            tool["name"] for tool in await transport.list_tools()
        ] == ["legacy-tool"]
        assert [
            _request_body(request).get("method") for request in calls
        ] == [
            "server/discover",
            "tools/list",
            "tools/list",
            "server/discover",
            "initialize",
            "notifications/initialized",
            "tools/list",
        ]

    asyncio.run(exercise())


def test_http_cached_era_recovery_rediscovers_once_for_widgets_list() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        phase = {"value": "latest"}

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if phase["value"] == "latest":
                if method == "server/discover":
                    return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
                if method == "widgets/list":
                    return _jsonrpc_result(
                        request,
                        {
                            "resultType": "complete",
                            "widgets": [{"widget_id": "latest"}],
                        },
                    )
            params = body.get("params")
            if (
                method == "widgets/list"
                and phase["value"] == "broken"
                and isinstance(params, dict)
                and "_meta" in params
            ):
                return httpx2.Response(404, content=b"")
            if method == "server/discover":
                return httpx2.Response(404, content=b"")
            if method == "initialize":
                return _jsonrpc_result(request, dict(_LEGACY_INITIALIZE))
            if method == "notifications/initialized":
                return httpx2.Response(202, content=b"")
            if method == "widgets/list":
                return _jsonrpc_result(
                    request,
                    {"widgets": [{"widget_id": "legacy"}]},
                )
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert await transport.list_widgets() == [{"widget_id": "latest"}]
        phase["value"] = "broken"
        assert await transport.list_widgets() == [{"widget_id": "legacy"}]
        assert [
            _request_body(request).get("method") for request in calls
        ] == [
            "server/discover",
            "widgets/list",
            "widgets/list",
            "server/discover",
            "initialize",
            "notifications/initialized",
            "widgets/list",
        ]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "failure", ["bare_400", "bare_404", "bare_405", "invalid_json"]
)
def test_http_tools_call_is_never_retried_on_cached_era_failure(
    failure: str,
) -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        phase = {"value": "latest"}

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            if method == "tools/call":
                if phase["value"] == "latest":
                    return _jsonrpc_result(request, dict(_CALL_RESULT))
                if failure == "invalid_json":
                    return httpx2.Response(
                        200,
                        content=b"not-json",
                        headers={"content-type": "application/json"},
                    )
                status = int(failure.split("_")[1])
                return httpx2.Response(status, content=b"")
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        _assert_ok_outcome(await transport.call_tool("status", {}))
        phase["value"] = "broken"
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.call_tool("status", {})
        if failure == "invalid_json":
            assert excinfo.value.code == "transport_invalid_response"
        else:
            assert excinfo.value.code == "transport_error"
            assert excinfo.value.http_status == int(failure.split("_")[1])
        assert [
            _request_body(request).get("method") for request in calls
        ] == ["server/discover", "tools/call", "tools/call"]

    asyncio.run(exercise())


def test_http_legacy_responses_parse_json_and_sse_without_result_type() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return httpx2.Response(404, content=b"")
            if method == "initialize":
                return _jsonrpc_result(
                    request,
                    dict(_LEGACY_INITIALIZE),
                    headers={MCP_SESSION_ID_HEADER: "sess"},
                )
            if method == "notifications/initialized":
                return httpx2.Response(202, content=b"")
            if method == "tools/list":
                request_id = body["id"]
                events = [
                    b": comment\n\n",
                    (
                        f'data: {{"jsonrpc":"2.0","id":{request_id},"result":{{"tools":[{{"name":"legacy","inputSchema":{{"type":"object"}}}}]}}}}\n\n'
                    ).encode(),
                ]
                return httpx2.Response(
                    200,
                    content=b"".join(events),
                    headers={"content-type": "text/event-stream"},
                )
            if method == "tools/call":
                return _jsonrpc_result(
                    request,
                    {
                        "content": [{"type": "text", "text": "ok"}],
                        "structuredContent": {"ok": True},
                        "isError": False,
                    },
                )
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert [
            tool["name"] for tool in await transport.list_tools()
        ] == ["legacy"]
        _assert_ok_outcome(await transport.call_tool("legacy", {}))

    asyncio.run(exercise())


def test_http_cached_latest_32022_rediscovery_falls_back_to_legacy() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        phase = {"value": "latest"}

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            params = body.get("params")
            if phase["value"] == "latest":
                if method == "server/discover":
                    return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
                if method == "tools/list":
                    return _jsonrpc_result(
                        request,
                        {
                            "resultType": "complete",
                            "tools": [
                                {
                                    "name": "latest",
                                    "inputSchema": {"type": "object"},
                                }
                            ],
                            "ttlMs": 0,
                            "cacheScope": "private",
                        },
                    )
            if method == "server/discover":
                return _jsonrpc_error(
                    request,
                    MCP_UNSUPPORTED_PROTOCOL_VERSION,
                    status=400,
                    data={"supported": [PROTOCOL_VERSION_LEGACY]},
                )
            if method == "initialize":
                return _jsonrpc_result(request, dict(_LEGACY_INITIALIZE))
            if method == "notifications/initialized":
                return httpx2.Response(202, content=b"")
            if method == "tools/list":
                if isinstance(params, dict) and "_meta" in params:
                    return _jsonrpc_error(
                        request,
                        MCP_UNSUPPORTED_PROTOCOL_VERSION,
                        status=400,
                        data={"supported": [PROTOCOL_VERSION_LEGACY]},
                    )
                return _jsonrpc_result(
                    request,
                    {
                        "tools": [
                            {
                                "name": "legacy",
                                "inputSchema": {"type": "object"},
                            }
                        ]
                    },
                )
            raise AssertionError(method)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert [t["name"] for t in await transport.list_tools()] == [
            "latest"
        ]
        phase["value"] = "negotiate"
        assert [t["name"] for t in await transport.list_tools()] == [
            "legacy"
        ]
        assert [
            _request_body(request).get("method") for request in calls
        ] == [
            "server/discover",
            "tools/list",
            "tools/list",
            "server/discover",
            "initialize",
            "notifications/initialized",
            "tools/list",
        ]

    asyncio.run(exercise())


def test_http_legacy_session_id_isolated_per_endpoint_and_auth() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        def expected_session(request: httpx2.Request) -> str:
            authorization = request.headers.get("authorization") or ""
            return f"session:{request.url.path}:{authorization}"

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            session = expected_session(request)
            if method == "server/discover":
                return httpx2.Response(404, content=b"")
            if method == "initialize":
                return _jsonrpc_result(
                    request,
                    dict(_LEGACY_INITIALIZE),
                    headers={MCP_SESSION_ID_HEADER: session},
                )
            if method == "notifications/initialized":
                assert (
                    request.headers.get(MCP_SESSION_ID_HEADER.lower())
                    == session
                )
                return httpx2.Response(202, content=b"")
            if method == "tools/list":
                assert (
                    request.headers.get(MCP_SESSION_ID_HEADER.lower())
                    == session
                )
                return _jsonrpc_result(
                    request,
                    {
                        "tools": [
                            {
                                "name": session,
                                "inputSchema": {"type": "object"},
                            }
                        ]
                    },
                )
            raise AssertionError(method)

        def build(
            endpoint: str, secret: str
        ) -> tuple[Integration, StreamableHttpTransport]:
            integration = _integration(
                endpoint=endpoint, auth_type="bearer"
            )
            return integration, StreamableHttpTransport(
                integration,
                secret=secret,
                transport=httpx2.MockTransport(handler),
                validator=_public_validator(),
                timeout=5.0,
            )

        first_integration, first = build(
            "https://mcp.example.test/mcp", "token-a"
        )
        _second_integration, second = build(
            "https://mcp.example.test/mcp", "token-b"
        )
        _third_integration, third = build(
            "https://mcp.example.test/other", "token-a"
        )
        expected = [
            "session:/mcp:Bearer token-a",
            "session:/mcp:Bearer token-b",
            "session:/other:Bearer token-a",
        ]
        for transport, session in zip(
            (first, second, third), expected, strict=True
        ):
            tools = await transport.list_tools()
            assert [tool["name"] for tool in tools] == [session]
        init_requests = [
            request
            for request in calls
            if _request_body(request).get("method") == "initialize"
        ]
        assert len(init_requests) == 3
        tools_requests = [
            request
            for request in calls
            if _request_body(request).get("method") == "tools/list"
        ]
        assert [
            request.headers.get(MCP_SESSION_ID_HEADER.lower())
            for request in tools_requests
        ] == expected

        from pda_mcp import transports as transports_module

        transports_module.close_integration_transport(first_integration)
        first_again = StreamableHttpTransport(
            first_integration,
            secret="token-a",
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        assert [
            tool["name"] for tool in await first_again.list_tools()
        ] == [expected[0]]
        assert (
            len(
                [
                    request
                    for request in calls
                    if _request_body(request).get("method")
                    == "initialize"
                ]
            )
            == 4
        )

    asyncio.run(exercise())


def test_transports_reexports_protocol_and_stdio_contracts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pda_mcp import protocol, stdio, transports

    assert transports.MAX_MCP_RESPONSE_BYTES == protocol.MAX_MCP_RESPONSE_BYTES
    assert transports.TransportUnavailable is protocol.TransportUnavailable
    assert transports.TransportTimeout is protocol.TransportTimeout
    assert transports.MCPToolCallOutcome is protocol.MCPToolCallOutcome
    assert transports.MCPInputRequired is protocol.MCPInputRequired
    assert transports.StdioTransport is stdio.StdioTransport
    assert (
        transports.validate_cwd_registration
        is stdio.validate_cwd_registration
    )
    assert transports.validate_cwd_runtime is stdio.validate_cwd_runtime
    assert callable(transports.close_integration_transport)
    assert transports.reset_stdio_processes is stdio.reset_stdio_processes
    assert StreamableHttpTransport.supports_tool_schema is True
    assert StreamableHttpTransport.supports_list_tools_bypass is True
    calls: list[int] = []
    monkeypatch.setattr(
        transports, "reset_stdio_processes", lambda: calls.append(1)
    )
    reset_transport_caches()
    assert calls == [1]


def test_http_prompt_and_resource_methods_round_trip() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []
        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(
                _latest_handler(
                    calls,
                    prompts=[
                        {
                            "name": "review",
                            "description": "Review code",
                            "arguments": [{"name": "code", "required": True}],
                        }
                    ],
                    resources=[
                        {
                            "uri": "contained://servers",
                            "name": "Managed servers",
                            "mimeType": "application/json",
                        }
                    ],
                    resource_templates=[
                        {
                            "uriTemplate": "contained://servers/{name}",
                            "name": "Server detail",
                        }
                    ],
                    prompt_results={
                        "review": {
                            "resultType": "complete",
                            "messages": [
                                {
                                    "role": "user",
                                    "content": {"type": "text", "text": "Review"},
                                }
                            ],
                        }
                    },
                    resource_results={
                        "contained://servers": {
                            "resultType": "complete",
                            "contents": [
                                {
                                    "uri": "contained://servers",
                                    "mimeType": "application/json",
                                    "text": "[\"mio\"]",
                                }
                            ],
                        }
                    },
                )
            ),
            validator=_public_validator(),
            timeout=5.0,
        )
        prompts = await transport.list_prompts()
        assert [prompt["name"] for prompt in prompts] == ["review"]
        resources = await transport.list_resources()
        assert [resource["uri"] for resource in resources] == [
            "contained://servers"
        ]
        templates = await transport.list_resource_templates()
        assert [template["name"] for template in templates] == ["Server detail"]
        prompt = await transport.get_prompt("review", {"code": "print(1)"})
        assert prompt.as_dict() == {
            "messages": [
                {
                    "role": "user",
                    "content": {"type": "text", "text": "Review"},
                }
            ],
            "truncated": False,
        }
        resource = await transport.read_resource("contained://servers")
        assert resource.as_dict() == {
            "contents": [
                {
                    "uri": "contained://servers",
                    "mime_type": "application/json",
                    "text": "[\"mio\"]",
                }
            ],
            "truncated": False,
        }
        methods = [_request_body(request).get("method") for request in calls]
        assert methods == [
            "server/discover",
            "prompts/list",
            "resources/list",
            "resources/templates/list",
            "prompts/get",
            "resources/read",
        ]
        prompt_request = calls[-2]
        prompt_body = _request_body(prompt_request)
        assert prompt_request.headers[MCP_NAME_HEADER.lower()] == encode_header_value(
            "review"
        )
        prompt_params = prompt_body["params"]
        assert prompt_params["name"] == "review"
        assert prompt_params["arguments"] == {"code": "print(1)"}
        assert (
            prompt_params["_meta"][META_PROTOCOL_VERSION]
            == PROTOCOL_VERSION_LATEST
        )
        resource_request = calls[-1]
        resource_body = _request_body(resource_request)
        assert resource_request.headers[
            MCP_NAME_HEADER.lower()
        ] == encode_header_value("contained://servers")
        assert resource_body["params"]["uri"] == "contained://servers"

    asyncio.run(exercise())


def test_http_prompts_list_paginates_with_empty_string_cursor() -> None:
    async def exercise() -> None:
        calls: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            calls.append(request)
            body = _request_body(request)
            method = body.get("method")
            if method == "server/discover":
                return _jsonrpc_result(request, dict(_LATEST_DISCOVER))
            if method == "prompts/list":
                params = body.get("params")
                cursor = params.get("cursor") if isinstance(params, dict) else None
                if cursor is None:
                    return _jsonrpc_result(
                        request,
                        {
                            "resultType": "complete",
                            "prompts": [{"name": "first"}],
                            "nextCursor": "",
                            "ttlMs": 10_000,
                            "cacheScope": "private",
                        },
                    )
                if cursor == "":
                    return _jsonrpc_result(
                        request,
                        {
                            "resultType": "complete",
                            "prompts": [{"name": "second"}],
                            "ttlMs": 10_000,
                            "cacheScope": "private",
                        },
                    )
            return _jsonrpc_error(request, JSONRPC_METHOD_NOT_FOUND, status=404)

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
            timeout=5.0,
        )
        prompts = await transport.list_prompts()
        assert [prompt["name"] for prompt in prompts] == ["first", "second"]

    asyncio.run(exercise())
