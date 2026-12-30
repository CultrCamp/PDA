"""End-to-end: single MCP manager, widget capability, isolation and audit (FR-11)."""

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
from pda_mcp.registry import build_registered_tools
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import MockMCPTransport
from pda_persistence.tools import MemoryToolStore
from pda_security.service import ToolService
from pda_security.tools import Effect, Principal, ToolRegistry, Trace

HTTP_HOST = "mcp.example.test"


def _manager(transports: dict[str, MockMCPTransport]) -> MCPManager:
    return MCPManager(
        InMemoryIntegrationStore(),
        http_allowlist=frozenset({HTTP_HOST}),
        command_allowlist=frozenset({"python"}),
        transport_factory=lambda integration, _secret: transports[integration.label],
    )


def _body(label: str, **overrides: object) -> IntegrationCreate:
    data: dict[str, object] = {
        "label": label,
        "kind": IntegrationKind.MCP_HTTP,
        "endpoint": f"https://{HTTP_HOST}/{label}",
    }
    data.update(overrides)
    return IntegrationCreate.model_validate(data)


def test_two_data_source_mcps_are_isolated_and_audited() -> None:
    async def exercise() -> None:
        owner = uuid4()
        transports = {
            "monitoring": MockMCPTransport(
                tools=[{"name": "status", "description": "read"}],
                widgets=[
                    {"widget_id": "card", "mode": "template", "template": "<p>ok</p>"}
                ],
                results={"status": {"state": "ok"}},
            ),
            "knowledge": MockMCPTransport(
                tools=[{"name": "search", "description": "read"}],
                results={"search": {"hits": 0}},
            ),
        }
        manager = _manager(transports)
        monitoring = await manager.register(owner, _body("monitoring"))
        knowledge = await manager.register(owner, _body("knowledge"))

        # Each integration exposes only its own tools.
        assert [t.name for t in await manager.list_tools(owner, monitoring.id)] == [
            "status"
        ]
        assert [t.name for t in await manager.list_tools(owner, knowledge.id)] == [
            "search"
        ]
        # Widgets are discovered automatically from the MCP that provides them.
        assert [
            w.widget_id for w in await manager.list_widgets(owner, monitoring.id)
        ] == ["card"]
        assert await manager.list_widgets(owner, knowledge.id) == []

        # Build the registry: widget render tool + normal tools share one manager.
        monitoring_tools = build_registered_tools(
            monitoring,
            await manager.list_tools(owner, monitoring.id),
            transports["monitoring"],
            effect=Effect.SERVER_READ,
            resource_id="monitoring",
        )
        knowledge_tools = build_registered_tools(
            knowledge,
            await manager.list_tools(owner, knowledge.id),
            transports["knowledge"],
            effect=Effect.SERVER_READ,
            resource_id="knowledge",
        )
        assert {t.definition.tool_id for t in monitoring_tools + knowledge_tools} == {
            "monitoring.status",
            "knowledge.search",
        }
        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry(monitoring_tools + knowledge_tools))
        principal = Principal(
            owner_id=owner, session_id=uuid4(), mode="enforce", authenticated=True
        )

        async def reader(*, revalidate: bool = False) -> Principal:
            return principal

        trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())
        call = await service.prepare(
            reader, trace, "monitoring.status", {"resource_id": "monitoring"}, uuid4()
        )
        receipt = await service.execute(
            reader, call.id, "monitoring.status", {"resource_id": "monitoring"}
        )
        assert receipt.status == "succeeded"
        assert receipt.result == {"state": "ok"}
        assert store.audit

        # Updating an enabled integration refreshes widgets and keeps tools.
        await manager.update(owner, monitoring.id, IntegrationUpdate(enabled=True))
        assert [
            w.widget_id for w in await manager.list_widgets(owner, monitoring.id)
        ] == ["card"]
        assert [t.name for t in await manager.list_tools(owner, monitoring.id)] == [
            "status"
        ]

        # Removing one integration leaves the other intact.
        await manager.remove(owner, monitoring.id)
        assert [i.id for i in await manager.list_integrations(owner)] == [knowledge.id]

    asyncio.run(exercise())


def test_disabled_integration_fails_closed_for_calls() -> None:
    async def exercise() -> None:
        owner = uuid4()
        transports = {
            "monitoring": MockMCPTransport(
                tools=[{"name": "status"}], results={"status": {"state": "ok"}}
            )
        }
        manager = _manager(transports)
        created = await manager.register(owner, _body("monitoring"))
        await manager.update(owner, created.id, IntegrationUpdate(enabled=False))
        with pytest.raises(MCPServerUnavailable):
            await manager.call_tool(owner, created.id, "status", {})

    asyncio.run(exercise())
