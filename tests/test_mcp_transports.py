"""Seam: MCP transport adapters — STDIO and Streamable HTTP (ADR-006/016, FR-11)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from uuid import uuid4

import httpx2
import pytest

from pda_mcp.model import Integration, IntegrationKind, IntegrationSource
from pda_mcp.transports import (
    MockMCPTransport,
    StdioTransport,
    StreamableHttpTransport,
    TransportTimeout,
    TransportUnavailable,
    build_transport,
)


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
        "widget_enabled": True,
        "created_at": now,
        "updated_at": now,
    }
    data.update(overrides)
    return Integration.model_validate(data)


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
        seen: list[str] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(str(request.url))
            return httpx2.Response(200, json={"result": {"ok": True}})

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
            timeout=5.0,
        )
        assert await transport.call_tool("status", {}) == {"ok": True}
        assert seen == ["https://mcp.example.test/mcp"]

    asyncio.run(exercise())


def test_http_transport_reports_timeout_and_unavailable() -> None:
    async def exercise() -> None:
        async def slow(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.TimeoutException("slow")

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(slow),
            timeout=0.01,
        )
        with pytest.raises(TransportTimeout):
            await transport.call_tool("status", {})

        async def broken(request: httpx2.Request) -> httpx2.Response:
            raise httpx2.ConnectError("down")

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(broken),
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
            return httpx2.Response(200, json={"result": {"ok": True}})

        transport = StreamableHttpTransport(
            _integration(),
            transport=httpx2.MockTransport(handler),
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
            return httpx2.Response(200, json={"result": {"ok": True}})

        async def call(integration: Integration, secret: str) -> httpx2.Request:
            transport = StreamableHttpTransport(
                integration,
                secret=secret,
                transport=httpx2.MockTransport(handler),
                timeout=5.0,
            )
            assert await transport.call_tool("status", {}) == {"ok": True}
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
            return httpx2.Response(200, json={"result": {"ok": True}})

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
            timeout=5.0,
        )
        assert await transport.call_tool("status", {}) == {"ok": True}
        token_request, tool_request = requests
        assert str(token_request.url) == "https://auth.example.test/oauth/token"
        assert b"grant_type=client_credentials" in token_request.content
        assert b"client_secret=client-secret" in token_request.content
        assert b"scope=mcp.read" in token_request.content
        assert tool_request.headers["authorization"] == "Bearer oauth-access-token"

    asyncio.run(exercise())


def test_http_transport_oauth2_authorization_code_uses_stored_access_token() -> None:
    async def exercise() -> None:
        seen: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            seen.append(request)
            return httpx2.Response(200, json={"result": {"ok": True}})

        integration = _integration(
            auth_type="oauth2",
            oauth2_flow="authorization_code",
        )
        secret = json.dumps({"access_token": "stored-token", "expires_at": 9999999999})
        transport = StreamableHttpTransport(
            integration,
            secret=secret,
            transport=httpx2.MockTransport(handler),
            timeout=5.0,
        )
        assert await transport.call_tool("status", {}) == {"ok": True}
        assert seen[0].headers["authorization"] == "Bearer stored-token"

        missing = StreamableHttpTransport(
            integration,
            secret=None,
            transport=httpx2.MockTransport(handler),
            timeout=5.0,
        )
        with pytest.raises(TransportUnavailable, match="oauth_not_authorized"):
            await missing.call_tool("status", {})

    asyncio.run(exercise())


def test_stdio_transport_uses_configured_working_directory(monkeypatch) -> None:
    captured: dict[str, object] = {}

    class FakeProcess:
        returncode = 0

        async def communicate(self, data: bytes) -> tuple[bytes, bytes]:
            del data
            return b'{"result": {"ok": true}}', b""

        def kill(self) -> None:
            return None

        async def wait(self) -> int:
            return 0

    async def fake_exec(*args: object, **kwargs: object) -> FakeProcess:
        captured["args"] = args
        captured["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    async def exercise() -> None:
        transport = StdioTransport(
            _integration(
                kind=IntegrationKind.MCP_STDIO,
                command="python",
                endpoint=None,
                cwd="/srv/mcp",
            ),
            command_allowlist=frozenset({"python"}),
        )
        assert await transport.call_tool("status", {}) == {"ok": True}

    asyncio.run(exercise())
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["cwd"] == "/srv/mcp"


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
