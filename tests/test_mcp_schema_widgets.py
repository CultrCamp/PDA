"""Seam: MCP schema validation, neutral matched widgets and untrusted fallback."""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import pytest

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_agent_runtime.tool_widget import ToolWidgetTemplate
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.testing import MemoryCaptureSink
from pda_mcp.catalog import build_owner_tools, owner_tool_widgets
from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    Integration,
    IntegrationCreate,
    IntegrationKind,
    IntegrationSource,
    IntegrationTool,
    IntegrationUpdate,
    WidgetOrigin,
    canonical_hash,
    template_hash,
)
from pda_mcp.protocol import MCPInputRequired, MCPToolCallOutcome
from pda_mcp.registry import build_registered_tools
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import MockMCPTransport
from pda_mcp.widgets import WidgetEngine
from pda_persistence.parts import TextPart, WidgetRecord
from pda_persistence.postgres import PostgresChat
from pda_persistence.tools import MemoryToolStore
from pda_providers.llm import LLMToolCall, LLMUsage
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    Principal,
    RegisteredTool,
    ToolArguments,
    ToolAudit,
    ToolDefinition,
    ToolError,
    ToolRegistry,
    Trace,
)
from pda_worker.chat import ChatWorker
from pda_worker.chat_tools import (
    UNTRUSTED_RESULT_PREFIX,
    build_chat_tool_session,
    tool_alias,
)
from test_chat_tool_loop import MODEL, _claim, _FakeStore, _ScriptedProvider

HTTP_HOST = "mcp.example.test"

INPUT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"target": {"type": "string"}},
    "required": ["target"],
    "additionalProperties": False,
}
OUTPUT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "state": {"type": "string"},
        "nested": {
            "type": "object",
            "properties": {"value": {"type": "integer"}},
        },
    },
    "required": ["state"],
}


def _integration(**overrides: object) -> Integration:
    now = datetime.now(UTC)
    data: dict[str, object] = {
        "id": uuid4(),
        "owner_id": uuid4(),
        "label": "monitoring",
        "kind": IntegrationKind.MCP_HTTP,
        "source": IntegrationSource.USER,
        "endpoint": f"https://{HTTP_HOST}/mcp",
        "enabled": True,
        "created_at": now,
        "updated_at": now,
    }
    data.update(overrides)
    return Integration.model_validate(data)


def _principal(owner_id) -> Principal:
    return Principal(
        owner_id=owner_id,
        session_id=None,
        mode="enforce",
        authenticated=True,
        role="owner",
        source="agent",
    )


def _reader(principal: Principal):
    async def read(*, revalidate: bool = False) -> Principal:
        del revalidate
        return principal

    return read


class _CountingTransport(MockMCPTransport):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_tool(self, name, arguments):
        self.calls.append((name, dict(arguments)))
        return await super().call_tool(name, arguments)


def _widget_id(tool_name: str) -> str:
    sanitized = re.sub(r"[^A-Za-z0-9_.-]", "_", tool_name)
    if sanitized == tool_name and len(sanitized) <= 59:
        return f"tool.{sanitized}"
    digest = hashlib.sha256(tool_name.encode()).hexdigest()[:8]
    return f"tool.{sanitized[:50]}_{digest}"


def test_manager_stores_schemas_and_refreshes_neutral_matched_widgets() -> None:
    async def exercise() -> None:
        store = InMemoryIntegrationStore()
        generated: list[tuple[str, object, object]] = []
        counter = {"n": 0}

        async def discover(integration, config):
            del integration, config
            return [
                {
                    "name": "status",
                    "description": "Read status",
                    "inputSchema": INPUT_SCHEMA,
                    "outputSchema": OUTPUT_SCHEMA,
                },
                {
                    "name": "plain",
                    "description": "Read plain",
                    "inputSchema": {"type": "object"},
                },
            ]

        async def widgets(integration, config):
            del integration, config
            return [
                {
                    "widget_id": "mcp-card",
                    "mode": "template",
                    "template": "<p>mcp</p>",
                }
            ]

        def generator(integration, tool):
            del integration
            generated.append((tool.name, tool.input_schema, tool.output_schema))
            counter["n"] += 1
            return f"<p>{{{{ state }}}}v{counter['n']}</p>"

        manager = MCPManager(
            store,
            widget_generator=generator,
        )
        manager.discover = discover
        manager.discover_widgets = widgets
        owner = uuid4()
        created = await manager.register(
            owner,
            IntegrationCreate(
                label="monitoring",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
            ),
        )

        tools = {
            tool.name: tool for tool in await manager.list_tools(owner, created.id)
        }
        assert tools["status"].input_schema == INPUT_SCHEMA
        assert tools["status"].output_schema == OUTPUT_SCHEMA
        assert tools["status"].schema_hash == canonical_hash(
            {"input": INPUT_SCHEMA, "output": OUTPUT_SCHEMA}
        )
        assert tools["plain"].input_schema == {"type": "object"}
        assert tools["plain"].output_schema is None
        assert [name for name, _input, _output in generated] == ["status"]

        widgets_after = await manager.list_widgets(owner, created.id)
        mcp_widgets = [w for w in widgets_after if w.origin is WidgetOrigin.MCP]
        neutral = [w for w in widgets_after if w.origin is WidgetOrigin.NEUTRAL]
        assert [w.widget_id for w in mcp_widgets] == ["mcp-card"]
        assert len(neutral) == 1
        widget = neutral[0]
        assert widget.widget_id == _widget_id("status")
        assert widget.tool_name == "status"
        assert widget.mode.value == "template"
        assert widget.version == 1
        assert widget.params_schema == OUTPUT_SCHEMA
        assert widget.template == "<p>{{ state }}v1</p>"
        assert widget.schema_fingerprint == canonical_hash({"output": OUTPUT_SCHEMA})

        # Refresh with the same schema reuses the existing matched widget.
        await manager.update(owner, created.id, IntegrationUpdate(enabled=True))
        assert len(generated) == 1
        unchanged = [
            w
            for w in await manager.list_widgets(owner, created.id)
            if w.origin is WidgetOrigin.NEUTRAL
        ]
        assert [w.version for w in unchanged] == [1]
        assert unchanged[0].template_hash == widget.template_hash

        # Description or inputSchema changes alone keep the existing widget.
        async def discover_description_changed(integration, config):
            del integration, config
            return [
                {
                    "name": "status",
                    "description": "Read status renamed",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"target": {"type": "string"}},
                    },
                    "outputSchema": OUTPUT_SCHEMA,
                },
                {
                    "name": "plain",
                    "description": "Read plain",
                    "inputSchema": {"type": "object"},
                },
            ]

        manager.discover = discover_description_changed
        await manager.update(owner, created.id, IntegrationUpdate(enabled=True))
        assert len(generated) == 1
        reused = [
            w
            for w in await manager.list_widgets(owner, created.id)
            if w.origin is WidgetOrigin.NEUTRAL
        ]
        assert [w.version for w in reused] == [1]
        assert reused[0].template_hash == widget.template_hash

        # outputSchema change regenerates and bumps the widget version.
        changed_output = {
            "type": "object",
            "properties": {
                "state": {"type": "string"},
                "count": {"type": "integer"},
            },
            "required": ["state"],
        }

        async def discover_changed(integration, config):
            del integration, config
            return [
                {
                    "name": "status",
                    "description": "Read status",
                    "inputSchema": INPUT_SCHEMA,
                    "outputSchema": changed_output,
                },
                {
                    "name": "plain",
                    "description": "Read plain",
                    "inputSchema": {"type": "object"},
                },
            ]

        manager.discover = discover_changed
        await manager.update(owner, created.id, IntegrationUpdate(enabled=True))
        assert len(generated) == 2
        regenerated = [
            w
            for w in await manager.list_widgets(owner, created.id)
            if w.origin is WidgetOrigin.NEUTRAL
        ]
        assert len(regenerated) == 1
        assert regenerated[0].version == 2
        assert regenerated[0].template == "<p>{{ state }}v2</p>"
        assert regenerated[0].params_schema == changed_output

        # Generation failure removes the stale matched widget but keeps tools/MCP widgets.
        def failing(integration, tool):
            del integration, tool
            raise RuntimeError("provider busy")

        manager.widget_generator = failing

        changed_output_again = {
            "type": "object",
            "properties": {
                "state": {"type": "string"},
                "count": {"type": "integer"},
                "note": {"type": "string"},
            },
            "required": ["state"],
        }

        async def discover_failed(integration, config):
            del integration, config
            return [
                {
                    "name": "status",
                    "description": "Read status changed again",
                    "inputSchema": INPUT_SCHEMA,
                    "outputSchema": changed_output_again,
                },
                {
                    "name": "plain",
                    "description": "Read plain",
                    "inputSchema": {"type": "object"},
                },
            ]

        manager.discover = discover_failed
        await manager.update(owner, created.id, IntegrationUpdate(enabled=True))
        after_failure = await manager.list_widgets(owner, created.id)
        assert not [w for w in after_failure if w.origin is WidgetOrigin.NEUTRAL]
        assert [w.widget_id for w in after_failure if w.origin is WidgetOrigin.MCP] == [
            "mcp-card"
        ]
        assert [t.name for t in await manager.list_tools(owner, created.id)] == [
            "status",
            "plain",
        ]

        # Invalid template also drops the stale matched widget without failing refresh.
        manager.widget_generator = lambda integration, tool: "{{ unclosed"
        manager.discover = discover_changed
        await manager.update(owner, created.id, IntegrationUpdate(enabled=True))
        assert not [
            w
            for w in await manager.list_widgets(owner, created.id)
            if w.origin is WidgetOrigin.NEUTRAL
        ]
        assert [t.name for t in await manager.list_tools(owner, created.id)] == [
            "status",
            "plain",
        ]

    asyncio.run(exercise())


def test_manager_records_sanitized_widget_generation_audit() -> None:
    async def exercise() -> None:
        audits: list[ToolAudit] = []
        store = InMemoryIntegrationStore()
        output_schema: dict[str, object] = {
            "type": "object",
            "properties": {"state": {"type": "string"}},
            "required": ["state"],
        }

        async def discover(integration, config):
            del integration, config
            return [
                {
                    "name": "status",
                    "description": "SENSITIVE_DESCRIPTION_SENTINEL",
                    "inputSchema": {"type": "object"},
                    "outputSchema": output_schema,
                }
            ]

        async def widgets(integration, config):
            del integration, config
            return []

        usage = LLMUsage(prompt_tokens=3, completion_tokens=4, total_tokens=7)
        manager = MCPManager(
            store,
            widget_generator=lambda integration, tool: ToolWidgetTemplate(
                template="<p>{{ state }}</p>", usage=usage
            ),
            widget_audit=audits.append,
        )
        manager.discover = discover
        manager.discover_widgets = widgets
        owner = uuid4()
        created = await manager.register(
            owner,
            IntegrationCreate(
                label="monitoring",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
            ),
        )
        fingerprint = canonical_hash({"output": output_schema})
        assert len(audits) == 1
        audit = audits[0]
        assert audit.namespace == "widget"
        assert audit.event == "succeeded"
        assert audit.code == "widget_generated"
        assert audit.owner_id == owner
        assert audit.arguments_hash == fingerprint
        assert audit.metadata == {
            "outcome": "succeeded",
            "schema_fingerprint": fingerprint,
            "template_hash": template_hash("<p>{{ state }}</p>"),
            "usage": {
                "prompt_tokens": 3,
                "completion_tokens": 4,
                "total_tokens": 7,
                "measured": True,
            },
        }
        dumped = audit.model_dump_json()
        assert "SENSITIVE_DESCRIPTION_SENTINEL" not in dumped
        assert "<p>{{ state }}</p>" not in dumped

        changed_schema = {
            "type": "object",
            "properties": {"state": {"type": "string"}, "extra": {"type": "integer"}},
        }

        async def discover_changed(integration, config):
            del integration, config
            return [
                {
                    "name": "status",
                    "description": "SENSITIVE_DESCRIPTION_SENTINEL",
                    "inputSchema": {"type": "object"},
                    "outputSchema": changed_schema,
                }
            ]

        def failing(integration, tool):
            del integration, tool
            raise RuntimeError("provider busy")

        manager.discover = discover_changed
        manager.widget_generator = failing
        await manager.update(owner, created.id, IntegrationUpdate(enabled=True))
        assert len(audits) == 2
        failed = audits[1]
        assert failed.event == "unknown"
        assert failed.code == "RuntimeError"
        assert failed.metadata is not None
        assert failed.metadata["outcome"] == "failed"
        assert failed.metadata["template_hash"] is None
        assert failed.metadata["schema_fingerprint"] != fingerprint

        manager.widget_generator = None
        await manager.update(owner, created.id, IntegrationUpdate(enabled=True))
        assert len(audits) == 3
        assert audits[2].code == "generator_unavailable"

    asyncio.run(exercise())


def test_tool_with_unvalidated_schema_stays_usable() -> None:
    async def exercise() -> None:
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: MockMCPTransport(
                results={"bad": {"ok": True}}
            ),
        )

        async def discover(integration, config):
            del integration, config
            return [
                {"name": "ok", "inputSchema": {"type": "object"}},
                {
                    "name": "bad",
                    "inputSchema": {
                        "type": "object",
                        "$ref": "https://evil.example/schema.json",
                    },
                },
            ]

        async def widgets(integration, config):
            del integration, config
            return []

        manager.discover = discover
        manager.discover_widgets = widgets
        owner = uuid4()
        created = await manager.register(
            owner,
            IntegrationCreate(
                label="monitoring",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
            ),
        )
        # The schema document is stored as sent and never rejects the tool (ADR-017).
        tools = await manager.list_tools(owner, created.id)
        assert [tool.name for tool in tools] == ["ok", "bad"]
        assert tools[1].input_schema == {
            "type": "object",
            "$ref": "https://evil.example/schema.json",
        }
        assert await manager.call_tool(owner, created.id, "bad", {}) == {"ok": True}

        # Legacy stored tools without input_schema are rejected before dispatch too.
        await manager.repository.replace_tools(
            owner,
            created.id,
            [
                IntegrationTool(
                    integration_id=created.id,
                    name="legacy",
                    input_schema=None,
                )
            ],
        )
        with pytest.raises(ToolError) as legacy_error:
            await manager.call_tool(owner, created.id, "legacy", {})
        assert legacy_error.value.code == "tool_schema_invalid"

    asyncio.run(exercise())


def test_manager_keeps_output_schema_and_skips_reserved_resource_id_property(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        manager = MCPManager(
            InMemoryIntegrationStore(),
        )

        async def discover(integration, config):
            del integration, config
            return [
                {
                    "name": "ok",
                    "inputSchema": {"type": "object"},
                },
                {
                    "name": "ref_output",
                    "inputSchema": {"type": "object"},
                    "outputSchema": {
                        "type": "object",
                        "$ref": "https://evil.example/output.json",
                    },
                },
                {
                    "name": "reserved_property",
                    "inputSchema": {
                        "type": "object",
                        "properties": {"resource_id": {"type": "string"}},
                    },
                },
            ]

        async def widgets(integration, config):
            del integration, config
            return []

        manager.discover = discover
        manager.discover_widgets = widgets
        owner = uuid4()
        with caplog.at_level(logging.WARNING):
            created = await manager.register(
                owner,
                IntegrationCreate(
                    label="monitoring",
                    kind=IntegrationKind.MCP_HTTP,
                    endpoint=f"https://{HTTP_HOST}/mcp",
                ),
            )
        assert [t.name for t in await manager.list_tools(owner, created.id)] == [
            "ok",
            "ref_output",
        ]
        warnings = [
            record.getMessage()
            for record in caplog.records
            if record.levelno == logging.WARNING
        ]
        assert len(warnings) == 1
        assert all("evil.example" not in message for message in warnings)

    asyncio.run(exercise())


def test_catalog_skips_schemaless_tools_and_owner_widgets_require_offered_tool() -> (
    None
):
    async def exercise() -> None:
        store = InMemoryIntegrationStore()
        manager = MCPManager(
            store,
            widget_generator=lambda integration, tool: "<p>{{ state }}</p>",
        )

        async def discover(integration, config):
            del integration, config
            return [
                {
                    "name": "status",
                    "description": "Read status",
                    "inputSchema": {"type": "object"},
                    "outputSchema": {"type": "object"},
                }
            ]

        async def widgets(integration, config):
            del integration, config
            return []

        manager.discover = discover
        manager.discover_widgets = widgets
        owner = uuid4()
        created = await manager.register(
            owner,
            IntegrationCreate(
                label="monitoring",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
                config_schema={"tool_effects": {"status": "server_read"}},
            ),
            source=IntegrationSource.BUNDLED,
        )
        registered = await build_owner_tools(manager, owner)
        assert [tool.definition.tool_id for tool in registered] == ["monitoring.status"]
        assert set(await owner_tool_widgets(manager, owner)) == {"monitoring.status"}

        tools = await manager.list_tools(owner, created.id)
        await store.replace_tools(
            owner,
            created.id,
            [tools[0].model_copy(update={"input_schema": None})],
        )
        assert await build_owner_tools(manager, owner) == []
        assert await owner_tool_widgets(manager, owner) == {}

    asyncio.run(exercise())


def test_tool_service_validates_input_schema_and_output_schema_without_retry() -> None:
    async def exercise() -> None:
        integration = _integration()
        transport = _CountingTransport(
            tools=[{"name": "status"}],
            results={"status": {"state": "ok"}},
        )
        tools = build_registered_tools(
            integration,
            [
                IntegrationTool(
                    integration_id=integration.id,
                    name="status",
                    schema_hash="schema-a",
                    input_schema=INPUT_SCHEMA,
                    output_schema=OUTPUT_SCHEMA,
                )
            ],
            transport,
            effect=Effect.SERVER_READ,
            resource_id="monitoring",
        )
        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry(tools))
        principal = _principal(integration.owner_id)
        reader = _reader(principal)
        trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())

        for bad in (
            {"resource_id": "monitoring"},
            {"resource_id": "monitoring", "target": 1},
            {"resource_id": "monitoring", "target": "x", "extra": 1},
        ):
            with pytest.raises(ToolError) as excinfo:
                await service.prepare(reader, trace, "monitoring.status", bad, uuid4())
            assert excinfo.value.code == "invalid_arguments"
        with pytest.raises(ToolError) as excinfo:
            await service.prepare(
                reader,
                trace,
                "monitoring.status",
                {"resource_id": "other", "target": "x"},
                uuid4(),
            )
        assert excinfo.value.code == "resource_scope_denied"
        assert transport.calls == []

        arguments = {"resource_id": "monitoring", "target": "x"}
        call = await service.prepare(
            reader, trace, "monitoring.status", arguments, uuid4()
        )
        receipt = await service.execute(reader, call.id, "monitoring.status", arguments)
        assert receipt.status == "succeeded"
        assert receipt.result == {"state": "ok"}
        assert transport.calls == [("status", {"target": "x"})]

        bad_transport = _CountingTransport(
            tools=[{"name": "status"}],
            results={"status": {"state": 123}},
        )
        bad_tools = build_registered_tools(
            integration,
            [
                IntegrationTool(
                    integration_id=integration.id,
                    name="status",
                    schema_hash="schema-a",
                    input_schema=INPUT_SCHEMA,
                    output_schema=OUTPUT_SCHEMA,
                )
            ],
            bad_transport,
            effect=Effect.SERVER_READ,
            resource_id="monitoring",
        )
        bad_store = MemoryToolStore()
        bad_service = ToolService(bad_store, ToolRegistry(bad_tools))
        bad_call = await bad_service.prepare(
            reader, trace, "monitoring.status", arguments, uuid4()
        )
        bad_receipt = await bad_service.execute(
            reader, bad_call.id, "monitoring.status", arguments
        )
        assert bad_receipt.status == "unknown"
        assert bad_receipt.result is None
        assert bad_receipt.error_code == "tool_output_invalid"
        assert len(bad_transport.calls) == 1
        assert bad_store.audit[-1].event == "unknown"
        assert bad_store.audit[-1].code == "tool_output_invalid"

    asyncio.run(exercise())


async def _chat_manager(
    owner,
    *,
    output_schema: dict[str, object] | None,
    generator,
) -> tuple[MCPManager, InMemoryIntegrationStore, MockMCPTransport]:
    integrations = InMemoryIntegrationStore()
    tool: dict[str, object] = {
        "name": "status",
        "description": "Read status",
        "inputSchema": INPUT_SCHEMA,
    }
    if output_schema is not None:
        tool["outputSchema"] = output_schema
    transport = MockMCPTransport(
        tools=[tool],
        results={"status": {"state": "ok", "nested": {"value": 1}}},
    )
    manager = MCPManager(
        integrations,
        transport_factory=lambda _, _secret: transport,
        widget_generator=generator,
    )
    await manager.register(
        owner,
        IntegrationCreate(
            label="monitoring",
            kind=IntegrationKind.MCP_HTTP,
            endpoint=f"https://{HTTP_HOST}/mcp",
            config_schema={"tool_effects": {"status": "server_read"}},
        ),
        source=IntegrationSource.BUNDLED,
    )
    return manager, integrations, transport


def _chat_worker(
    tmp_path,
    owner,
    claim,
    store,
    provider,
    *,
    engine: WidgetEngine,
    manager: MCPManager,
) -> tuple[ChatWorker, MemoryToolStore]:
    gateway = LLMGateway(
        provider,
        slot_store=LLMSlotStore.initialize(
            tmp_path / f"slot-{uuid4()}", subscription_id=owner
        ),
        timeout_seconds=2,
    )
    tool_store = MemoryToolStore()
    return (
        ChatWorker(
            cast(PostgresChat, store),
            MainAgent(gateway, MODEL),
            owner,
            widget_engine=engine,
            tool_service=ToolService(tool_store, ToolRegistry()),
            mcp_manager=manager,
            result_allowlists={"monitoring.status": {"state", "nested"}},
        ),
        tool_store,
    )


def test_chat_exposes_input_schema_and_auto_renders_matched_widget(tmp_path) -> None:
    async def exercise() -> None:
        owner = uuid4()
        template = (
            "<section><p>{{ state }}</p><span>{{ nested.value }}</span></section>"
        )
        manager, integrations, _transport = await _chat_manager(
            owner,
            output_schema=OUTPUT_SCHEMA,
            generator=lambda integration, tool: template,
        )
        engine = WidgetEngine(integrations)
        alias = tool_alias("monitoring.status")
        provider = _ScriptedProvider(
            [
                {
                    "tool_calls": (
                        LLMToolCall(
                            id="call-1",
                            name=alias,
                            arguments='{"target":"now"}',
                        ),
                    )
                },
                {
                    "deltas": (
                        '{"version":1,"chat":"상태입니다.","voice":"상태입니다."}',
                    )
                },
            ]
        )
        claim = _claim(owner)
        store = _FakeStore(claim=claim, history=[("user", "상태")])
        worker, tool_store = _chat_worker(
            tmp_path,
            owner,
            claim,
            store,
            provider,
            engine=engine,
            manager=manager,
        )

        assert await worker.tick() is True
        definition = next(
            tool for tool in provider.requests[0].tools if tool.name == alias
        )
        assert definition.parameters == {
            "type": "object",
            "properties": {"target": {"type": "string"}},
            "required": ["target"],
            "additionalProperties": False,
        }
        assert "payload" not in definition.parameters.get("properties", {})
        assert "resource_id" not in definition.parameters.get("properties", {})
        tool_message = next(
            message
            for message in provider.requests[1].messages
            if message.role == "tool"
        )
        assert tool_message.text.startswith(UNTRUSTED_RESULT_PREFIX)
        assert '"untrusted_data":true' in tool_message.text
        assert '"state":"ok"' in tool_message.text

        stored = store.parts[-1]
        assert stored[0] == TextPart(text="상태입니다.")
        assert isinstance(stored[1], WidgetRecord)
        widget = stored[1]
        assert widget.part.widget_id == _widget_id("status")
        assert widget.part.mode == "template"
        assert widget.part.widget_version == 1
        assert widget.part.html == ("<section><p>ok</p><span>1</span></section>")
        assert widget.template == template
        assert widget.data == {"state": "ok", "nested": {"value": 1}}
        assert widget.guideline is None
        assert widget.source is None
        assert store.finished == [("chat.completed", "상태입니다.", None)]
        audits = [
            audit for audit in tool_store.audit if audit.tool_id == "monitoring.status"
        ]
        assert [audit.event for audit in audits] == [
            "proposed",
            "claimed",
            "succeeded",
        ]

    asyncio.run(exercise())


@pytest.mark.parametrize("output_schema", [None, OUTPUT_SCHEMA])
def test_chat_without_matched_widget_keeps_output_untrusted_only(
    tmp_path, output_schema: dict[str, object] | None
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager, integrations, _transport = await _chat_manager(
            owner,
            output_schema=output_schema,
            generator=None,
        )
        engine = WidgetEngine(integrations)
        alias = tool_alias("monitoring.status")
        provider = _ScriptedProvider(
            [
                {
                    "tool_calls": (
                        LLMToolCall(
                            id="call-1",
                            name=alias,
                            arguments='{"target":"now"}',
                        ),
                    )
                },
                {
                    "deltas": (
                        '{"version":1,"chat":"상태입니다.","voice":"상태입니다."}',
                    )
                },
            ]
        )
        claim = _claim(owner)
        store = _FakeStore(claim=claim, history=[("user", "상태")])
        worker, _tool_store = _chat_worker(
            tmp_path,
            owner,
            claim,
            store,
            provider,
            engine=engine,
            manager=manager,
        )

        assert await worker.tick() is True
        definition = next(
            tool for tool in provider.requests[0].tools if tool.name == alias
        )
        assert definition.parameters["properties"] == {"target": {"type": "string"}}
        tool_message = next(
            message
            for message in provider.requests[1].messages
            if message.role == "tool"
        )
        assert tool_message.text.startswith(UNTRUSTED_RESULT_PREFIX)
        assert '"untrusted_data":true' in tool_message.text
        assert store.parts[-1] == (TextPart(text="상태입니다."),)
        assert store.finished == [("chat.completed", "상태입니다.", None)]

    asyncio.run(exercise())


def test_chat_matched_widget_render_failure_omits_widget_and_keeps_text(
    tmp_path, caplog: pytest.LogCaptureFixture
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager, integrations, _transport = await _chat_manager(
            owner,
            output_schema=OUTPUT_SCHEMA,
            generator=lambda integration, tool: "<p>{{ missing }}</p>",
        )
        engine = WidgetEngine(integrations)
        alias = tool_alias("monitoring.status")
        provider = _ScriptedProvider(
            [
                {
                    "tool_calls": (
                        LLMToolCall(
                            id="call-1",
                            name=alias,
                            arguments='{"target":"now"}',
                        ),
                    )
                },
                {"deltas": ("텍스트만 유지합니다.",)},
            ]
        )
        claim = _claim(owner)
        store = _FakeStore(claim=claim, history=[("user", "상태")])
        worker, _tool_store = _chat_worker(
            tmp_path,
            owner,
            claim,
            store,
            provider,
            engine=engine,
            manager=manager,
        )

        with caplog.at_level(logging.WARNING):
            assert await worker.tick() is True
        assert store.parts[-1] == (TextPart(text="텍스트만 유지합니다."),)
        assert store.finished == [("chat.completed", "텍스트만 유지합니다.", None)]
        assert any(
            "widget_render_failed" in record.getMessage() for record in caplog.records
        )

    asyncio.run(exercise())


def test_matched_widget_render_cancellation_emits_no_widget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager, integrations, _transport = await _chat_manager(
            owner,
            output_schema=OUTPUT_SCHEMA,
            generator=lambda integration, tool: "<p>{{ state }}</p>",
        )
        engine = WidgetEngine(integrations)

        async def cancelled(*args: object, **kwargs: object) -> None:
            del args, kwargs
            raise asyncio.CancelledError

        monkeypatch.setattr(engine, "render", cancelled)
        service = ToolService(MemoryToolStore(), ToolRegistry())
        principal = _principal(owner)
        session = await build_chat_tool_session(
            service,
            owner,
            principal=principal,
            correlation_id=uuid4(),
            job_id=uuid4(),
            mcp_manager=manager,
            widget_engine=engine,
        )
        assert session is not None
        alias = tool_alias("monitoring.status")
        with pytest.raises(asyncio.CancelledError):
            await session.execute(
                LLMToolCall(
                    id="call-1",
                    name=alias,
                    arguments='{"target":"now"}',
                ),
                request_id=uuid4(),
            )
        assert session.rendered_widgets == []

    asyncio.run(exercise())


def test_refresh_logs_manifest_steps(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        store = InMemoryIntegrationStore()
        template = "<p>{{ state }}</p>"
        manager = MCPManager(
            store,
            widget_generator=lambda integration, tool: template,
        )

        async def discover(integration, config):
            del integration, config
            return [
                {
                    "name": "status",
                    "description": "Read status",
                    "inputSchema": INPUT_SCHEMA,
                    "outputSchema": OUTPUT_SCHEMA,
                },
                {
                    "name": "plain",
                    "description": "Read plain",
                    "inputSchema": {"type": "object"},
                },
            ]

        async def widgets(integration, config):
            del integration, config
            return []

        manager.discover = discover
        manager.discover_widgets = widgets
        owner = uuid4()
        with caplog.at_level(logging.INFO, logger="pda_mcp.manager"):
            await manager.register(
                owner,
                IntegrationCreate(
                    label="monitoring",
                    kind=IntegrationKind.MCP_HTTP,
                    endpoint=f"https://{HTTP_HOST}/mcp",
                ),
            )
        messages = [record.getMessage() for record in caplog.records]
        assert "monitoring refresh start" in messages
        assert any(
            "monitoring list of available tools:" in message
            and "status" in message
            and "plain" in message
            for message in messages
        )
        assert "monitoring save complete" in messages
        assert "monitoring refresh complete" in messages

    asyncio.run(exercise())


def test_widget_template_generation_logs_are_widget_component_events() -> None:
    sink = MemoryCaptureSink()
    stream = io.StringIO()
    template = "<p>{{ state }}</p>"

    async def exercise() -> None:
        store = InMemoryIntegrationStore()
        manager = MCPManager(
            store,
            widget_generator=lambda integration, tool: template,
        )

        async def discover(integration, config):
            del integration, config
            return [
                {
                    "name": "status",
                    "description": "Read status",
                    "inputSchema": INPUT_SCHEMA,
                    "outputSchema": OUTPUT_SCHEMA,
                },
                {
                    "name": "plain",
                    "description": "Read plain",
                    "inputSchema": {"type": "object"},
                },
            ]

        async def widgets(integration, config):
            del integration, config
            return []

        manager.discover = discover
        manager.discover_widgets = widgets
        await manager.register(
            uuid4(),
            IntegrationCreate(
                label="monitoring",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
            ),
        )

    shutdown_logging(timeout=2.0)
    configure_logging(LoggingRuntimeConfig(stream=stream, extra_sinks=[sink]))
    try:
        asyncio.run(exercise())
    finally:
        shutdown_logging(timeout=2.0)

    candidates = sink.find(event="widget.template.candidates")
    assert len(candidates) == 1
    assert candidates[0].component == "widget"
    assert candidates[0].fields["integration"] == "monitoring"
    assert candidates[0].fields["tools"] == ["status"]

    received = sink.find(event="widget.template.received")
    assert len(received) == 1
    assert received[0].component == "widget"
    assert received[0].fields["tool"] == "status"
    assert received[0].fields["widget_id"] == "tool.status"
    assert received[0].fields["template_len"] == len(template)

    generated = sink.find(event="widget.template.generated")
    assert len(generated) == 1
    assert generated[0].component == "widget"
    assert generated[0].fields["tool"] == "status"
    assert generated[0].fields["widget_id"] == "tool.status"
    assert generated[0].fields["template_hash"] == template_hash(template)[:12]

    # LOG-20: the raw model-generated template body must not reach logs.
    serialized = "\n".join(
        json.dumps(item, ensure_ascii=False) for item in sink.dicts
    )
    assert template not in serialized
    assert template not in stream.getvalue()


def test_neutral_widget_ids_are_readable_and_rename_legacy_hashes() -> None:
    async def exercise() -> None:
        store = InMemoryIntegrationStore()
        manager = MCPManager(
            store,
            widget_generator=lambda integration, tool: "<p>{{ state }}</p>",
        )
        long_name = "a" * 64
        special_name = "calendar/read:today"

        async def discover(integration, config):
            del integration, config
            return [
                {
                    "name": "status",
                    "inputSchema": INPUT_SCHEMA,
                    "outputSchema": OUTPUT_SCHEMA,
                },
                {
                    "name": special_name,
                    "inputSchema": INPUT_SCHEMA,
                    "outputSchema": OUTPUT_SCHEMA,
                },
                {
                    "name": long_name,
                    "inputSchema": INPUT_SCHEMA,
                    "outputSchema": OUTPUT_SCHEMA,
                },
            ]

        async def widgets(integration, config):
            del integration, config
            return []

        manager.discover = discover
        manager.discover_widgets = widgets
        owner = uuid4()
        created = await manager.register(
            owner,
            IntegrationCreate(
                label="monitoring",
                kind=IntegrationKind.MCP_HTTP,
                endpoint=f"https://{HTTP_HOST}/mcp",
            ),
        )
        items = {
            widget.tool_name: widget
            for widget in await manager.list_widgets(owner, created.id)
            if widget.origin is WidgetOrigin.NEUTRAL
        }
        assert items["status"].widget_id == "tool.status"
        assert items[special_name].widget_id == _widget_id(special_name)
        assert items[special_name].widget_id.startswith("tool.calendar_read_today_")
        assert len(items[special_name].widget_id) <= 64
        assert items[long_name].widget_id == _widget_id(long_name)
        assert len(items[long_name].widget_id) == 64

        legacy = items["status"].model_copy(update={"widget_id": "tool." + "0" * 24})
        await store.replace_widgets(owner, created.id, [legacy])
        await manager.update(owner, created.id, IntegrationUpdate(enabled=True))
        refreshed = {
            widget.tool_name: widget
            for widget in await manager.list_widgets(owner, created.id)
            if widget.origin is WidgetOrigin.NEUTRAL
        }
        assert refreshed["status"].widget_id == "tool.status"
        assert refreshed["status"].template_hash == legacy.template_hash

    asyncio.run(exercise())


class _OutcomeTransport(MockMCPTransport):
    def __init__(self, outcomes: dict[str, object]) -> None:
        super().__init__()
        self.outcomes = outcomes
        self.calls = 0

    async def call_tool(self, name, arguments):
        del name, arguments
        self.calls += 1
        outcome = self.outcomes["status"]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


@pytest.mark.parametrize(
    "value",
    [["a", 1], "text", 7, 1.5, True, None],
)
def test_tool_service_accepts_non_object_json_results(value: object) -> None:
    async def exercise() -> None:
        integration = _integration()
        transport = _OutcomeTransport(
            {
                "status": MCPToolCallOutcome(
                    structured_content=value,
                    has_structured_content=True,
                )
            }
        )
        tools = build_registered_tools(
            integration,
            [
                IntegrationTool(
                    integration_id=integration.id,
                    name="status",
                    input_schema={"type": "object"},
                )
            ],
            transport,
            effect=Effect.SERVER_READ,
            resource_id="monitoring",
        )
        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry(tools))
        principal = _principal(integration.owner_id)
        reader = _reader(principal)
        arguments = {"resource_id": "monitoring"}
        call = await service.prepare(
            reader,
            Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4()),
            "monitoring.status",
            arguments,
            uuid4(),
        )
        receipt = await service.execute(
            reader, call.id, "monitoring.status", arguments
        )
        assert receipt.status == "succeeded"
        assert receipt.result == value
        assert store.calls[call.id].status == "succeeded"
        assert transport.calls == 1

    asyncio.run(exercise())


def test_tool_service_rejects_non_finite_json_result() -> None:
    async def exercise() -> None:
        owner_id = uuid4()

        async def invoke(arguments: ToolArguments, trace: Trace) -> float:
            del arguments, trace
            return float("nan")

        tool = RegisteredTool(
            ToolDefinition(
                tool_id="fixture",
                effect=Effect.SERVER_READ,
                argument_type=ToolArguments,
                roles=frozenset({"owner"}),
                resources=frozenset({"monitoring"}),
            ),
            invoke,
        )
        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry([tool]))
        principal = _principal(owner_id)
        reader = _reader(principal)
        arguments = {"resource_id": "monitoring"}
        call = await service.prepare(
            reader,
            Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4()),
            "fixture",
            arguments,
            uuid4(),
        )
        receipt = await service.execute(
            reader, call.id, "fixture", arguments
        )
        assert receipt.status == "unknown"
        assert receipt.error_code == "tool_adapter_failed"
        assert store.calls[call.id].status == "unknown"

    asyncio.run(exercise())


def test_tool_service_blocks_input_required_without_retry_or_request_state() -> None:
    async def exercise() -> None:
        integration = _integration()
        transport = _OutcomeTransport(
            {
                "status": MCPInputRequired(
                    has_input_requests=True, has_request_state=True
                )
            }
        )
        tools = build_registered_tools(
            integration,
            [
                IntegrationTool(
                    integration_id=integration.id,
                    name="status",
                    input_schema={"type": "object"},
                )
            ],
            transport,
            effect=Effect.SERVER_READ,
            resource_id="monitoring",
        )
        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry(tools))
        principal = _principal(integration.owner_id)
        reader = _reader(principal)
        arguments = {"resource_id": "monitoring"}
        call = await service.prepare(
            reader,
            Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4()),
            "monitoring.status",
            arguments,
            uuid4(),
        )
        with pytest.raises(ToolError) as excinfo:
            await service.execute(
                reader, call.id, "monitoring.status", arguments
            )
        assert excinfo.value.code == "tool_input_required"
        assert transport.calls == 1
        assert store.calls[call.id].status == "blocked"
        assert store.audit[-1].event == "denied"
        assert store.audit[-1].code == "tool_input_required"
        dumped = " ".join(audit.model_dump_json() for audit in store.audit)
        assert "requestState" not in dumped
        assert "inputRequests" not in dumped

    asyncio.run(exercise())
