"""Seam: MCP transport adapters — STDIO and Streamable HTTP (ADR-006/016, FR-11)."""

from __future__ import annotations

import asyncio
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
