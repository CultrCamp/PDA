"""Seam: manager uses transport adapter for discovery and calls (ADR-016)."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    IntegrationCreate,
    IntegrationKind,
    IntegrationUpdate,
    MCPServerUnavailable,
)
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import MockMCPTransport, TransportUnavailable

HTTP_HOST = "mcp.example.test"


def test_manager_uses_transport_factory_for_discovery_and_calls() -> None:
    async def exercise() -> None:
        transport = MockMCPTransport(
            tools=[{"name": "status", "description": "read"}],
            widgets=[{"widget_id": "card", "mode": "template", "template": "<p>x</p>"}],
            results={"status": {"state": "ok"}},
        )
        manager = MCPManager(
            InMemoryIntegrationStore(),
            http_allowlist=frozenset({HTTP_HOST}),
            transport_factory=lambda integration: transport,
        )
        owner = uuid4()
        created = await manager.register(
            owner,
            IntegrationCreate.model_validate(
                {
                    "label": "monitoring",
                    "kind": IntegrationKind.MCP_HTTP,
                    "endpoint": f"https://{HTTP_HOST}/mcp",
                    "widget_enabled": True,
                }
            ),
        )
        assert [t.name for t in await manager.list_tools(owner, created.id)] == [
            "status"
        ]
        assert [w.widget_id for w in await manager.list_widgets(owner, created.id)] == [
            "card"
        ]
        assert await manager.call_tool(owner, created.id, "status", {}) == {
            "state": "ok"
        }
        # Disabling the integration blocks calls and hides tools/widgets.
        await manager.update(owner, created.id, IntegrationUpdate(enabled=False))
        with pytest.raises(MCPServerUnavailable):
            await manager.call_tool(owner, created.id, "status", {})
        assert await manager.list_tools(owner, created.id) == []

    asyncio.run(exercise())


def test_manager_reports_transport_failure_as_unavailable() -> None:
    async def exercise() -> None:
        async def broken_factory(integration):
            raise TransportUnavailable("transport_unavailable")

        manager = MCPManager(
            InMemoryIntegrationStore(),
            http_allowlist=frozenset({HTTP_HOST}),
            transport_factory=broken_factory,
        )
        owner = uuid4()
        with pytest.raises(MCPServerUnavailable):
            await manager.register(
                owner,
                IntegrationCreate.model_validate(
                    {
                        "label": "monitoring",
                        "kind": IntegrationKind.MCP_HTTP,
                        "endpoint": f"https://{HTTP_HOST}/mcp",
                    }
                ),
            )

    asyncio.run(exercise())


def test_changed_destination_cannot_replace_a_bound_source_at_dispatch() -> None:
    async def exercise() -> None:
        manager = MCPManager(
            InMemoryIntegrationStore(),
            http_allowlist=frozenset({HTTP_HOST}),
            transport_factory=lambda _: MockMCPTransport(
                results={"http.read": {"ok": True}}
            ),
        )
        owner = uuid4()
        item = await manager.register(
            owner, IntegrationCreate(label="site", endpoint=f"https://{HTTP_HOST}/a")
        )
        with pytest.raises(ValueError, match="endpoint_not_allowed"):
            await manager.update(
                owner, item.id, IntegrationUpdate(endpoint="https://other.invalid")
            )
        assert await manager.get(owner, item.id) == item
        await manager.update(
            owner, item.id, IntegrationUpdate(endpoint=f"https://{HTTP_HOST}/b")
        )
        with pytest.raises(MCPServerUnavailable, match="integration_changed"):
            await manager.call_tool(
                owner, item.id, "http.read", {}, expected_integration=item
            )

    asyncio.run(exercise())
