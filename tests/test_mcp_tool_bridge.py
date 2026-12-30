"""Seam: MCP tools bridged into ToolService with auth/scope/audit (ADR-006/016)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from pda_mcp.model import (
    Integration,
    IntegrationKind,
    IntegrationSource,
    IntegrationTool,
)
from pda_mcp.registry import MCPToolArguments, build_registered_tools
from pda_mcp.transports import MockMCPTransport
from pda_persistence.tools import MemoryToolStore
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    Principal,
    ToolDefinition,
    ToolError,
    ToolRegistry,
    Trace,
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
        "created_at": now,
        "updated_at": now,
    }
    data.update(overrides)
    return Integration.model_validate(data)


def _principal(owner_id) -> Principal:
    return Principal(
        owner_id=owner_id, session_id=uuid4(), mode="enforce", authenticated=True
    )


def _trace() -> Trace:
    return Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())


def _reader(principal: Principal):
    async def read(*, revalidate: bool = False) -> Principal:
        return principal

    return read


def test_discovered_mcp_tool_runs_through_policy_and_audit_wrapper() -> None:
    async def exercise() -> None:
        integration = _integration()
        transport = MockMCPTransport(
            tools=[{"name": "status", "description": "read"}],
            results={"status": {"state": "ok"}},
        )
        tools = build_registered_tools(
            integration,
            [
                IntegrationTool(
                    input_schema={"type": "object"},
                    integration_id=integration.id,
                    name="status",
                )
            ],
            transport,
            effect=Effect.SERVER_READ,
            resource_id="monitoring",
        )
        assert [tool.definition.tool_id for tool in tools] == ["monitoring.status"]
        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry(tools))
        principal = _principal(integration.owner_id)
        reader = _reader(principal)
        trace = _trace()
        call = await service.prepare(
            reader,
            trace,
            "monitoring.status",
            {"resource_id": "monitoring"},
            uuid4(),
        )
        receipt = await service.execute(
            reader, call.id, "monitoring.status", {"resource_id": "monitoring"}
        )
        assert receipt.status == "succeeded"
        assert receipt.result == {"state": "ok"}
        # Audit records carry the tool namespace by default.
        assert all(record.namespace == "tool" for record in store.audit)

    asyncio.run(exercise())


def test_widget_tool_uses_widget_audit_namespace_and_requires_active_integration() -> (
    None
):
    async def exercise() -> None:
        integration = _integration()
        transport = MockMCPTransport(
            tools=[{"name": "status"}], results={"status": {"state": "ok"}}
        )
        tools = build_registered_tools(
            integration,
            [
                IntegrationTool(
                    input_schema={"type": "object"},
                    integration_id=integration.id,
                    name="status",
                )
            ],
            transport,
            effect=Effect.SERVER_READ,
            resource_id="monitoring",
            audit_namespace="widget",
        )
        assert tools[0].definition.audit_namespace == "widget"
        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry(tools))
        principal = _principal(integration.owner_id)
        reader = _reader(principal)
        call = await service.prepare(
            reader,
            _trace(),
            "monitoring.status",
            {"resource_id": "monitoring"},
            uuid4(),
        )
        await service.execute(
            reader, call.id, "monitoring.status", {"resource_id": "monitoring"}
        )
        assert all(record.namespace == "widget" for record in store.audit)

    asyncio.run(exercise())


def test_disabled_integration_tools_are_denied() -> None:
    async def exercise() -> None:
        integration = _integration(enabled=False)
        transport = MockMCPTransport(tools=[{"name": "status"}])
        tools = build_registered_tools(
            integration,
            [
                IntegrationTool(
                    input_schema={"type": "object"},
                    integration_id=integration.id,
                    name="status",
                )
            ],
            transport,
            effect=Effect.SERVER_READ,
            resource_id="monitoring",
        )
        assert tools[0].definition.enabled is False
        service = ToolService(MemoryToolStore(), ToolRegistry(tools))
        principal = _principal(integration.owner_id)
        reader = _reader(principal)
        with pytest.raises(ToolError) as excinfo:
            await service.prepare(
                reader,
                _trace(),
                "monitoring.status",
                {"resource_id": "monitoring"},
                uuid4(),
            )
        assert excinfo.value.code == "tool_disabled"

    asyncio.run(exercise())


def test_tool_definition_fingerprint_changes_when_schema_hash_changes() -> None:
    base = ToolDefinition(
        tool_id="monitoring.status",
        effect=Effect.SERVER_READ,
        argument_type=MCPToolArguments,
        roles=frozenset({"owner"}),
        resources=frozenset({"monitoring"}),
        transport="mcp",
    )
    with_schema = base.model_copy(update={"schema_hash": "schema-a"})
    changed = base.model_copy(update={"schema_hash": "schema-b"})
    assert with_schema.fingerprint() != base.fingerprint()
    assert with_schema.fingerprint() != changed.fingerprint()
    assert base.fingerprint() == base.model_copy().fingerprint()


def test_registered_mcp_tool_definition_carries_schema_hash() -> None:
    integration = _integration()
    transport = MockMCPTransport(tools=[{"name": "status"}])
    tools = build_registered_tools(
        integration,
        [
            IntegrationTool(
                input_schema={"type": "object"},
                integration_id=integration.id,
                name="status",
                schema_hash="schema-a",
            )
        ],
        transport,
        effect=Effect.SERVER_READ,
        resource_id="monitoring",
    )
    assert tools[0].definition.schema_hash == "schema-a"
