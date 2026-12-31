"""Seam: Postgres-backed integration/widget store (ADR-016, FR-11)."""

from __future__ import annotations

import asyncio
import logging
import secrets
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    MAX_TOOL_DESCRIPTION_CHARS,
    IntegrationCreate,
    IntegrationKind,
    IntegrationUpdate,
    WidgetMode,
    WidgetOrigin,
    canonical_hash,
    template_hash,
)
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.integrations import PostgresIntegrationStore
from pda_persistence.schema import integration_tool, owner
from pda_persistence.settings import ChatCipher
from pda_security.tools import Effect


async def _owner(sessions) -> UUID:
    owner_id = uuid4()
    async with sessions() as session, session.begin():
        await session.execute(owner.insert().values(id=owner_id))
    return owner_id


def test_postgres_integration_store_round_trips_and_isolates_owner(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn, Path("migrations"))
        engine = create_engine(postgres_dsn)
        sessions = create_sessionmaker(engine)
        try:
            cipher = ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
            store = PostgresIntegrationStore(sessions, cipher)
            owner_a = await _owner(sessions)
            # Single-owner product: another owner UUID has no rows and sees nothing.
            owner_b = uuid4()
            manager = MCPManager(
                store,
                command_allowlist=frozenset({"python"}),
                cwd_allowlist=frozenset({"/srv/mcp"}),
            )

            async def discover(integration, config):
                return [
                    {
                        "inputSchema": {"type": "object"},
                        "name": "status",
                        "description": "read",
                        "effect": "server_write",
                    }
                ]

            async def widgets(integration, config):
                return [
                    {
                        "widget_id": "card",
                        "mode": "template",
                        "template": "<p>{{ state }}</p>",
                        "placement": "screen",
                    }
                ]

            async def prompts(integration, config):
                return [
                    {
                        "name": "review",
                        "description": "Review code",
                        "arguments": [
                            {"name": "code", "description": "Code", "required": True}
                        ],
                    }
                ]

            async def resources(integration, config):
                return [
                    {
                        "uri": "contained://servers",
                        "name": "Managed servers",
                        "description": "Server list",
                        "mimeType": "application/json",
                    }
                ]

            async def resource_templates(integration, config):
                return [
                    {
                        "uriTemplate": "contained://servers/{name}",
                        "name": "Server detail",
                        "mimeType": "application/json",
                    }
                ]

            manager.discover = discover
            manager.discover_widgets = widgets
            manager.discover_prompts = prompts
            manager.discover_resources = resources
            manager.discover_resource_templates = resource_templates
            created = await manager.register(
                owner_a,
                IntegrationCreate(
                    label="monitoring",
                    kind=IntegrationKind.MCP_HTTP,
                    endpoint="https://mcp.example.test/mcp",
                    auth_type="bearer",
                    secret="mcp-pg-secret-value",
                    config_schema={"tool_effects": {"status": "server_write"}},
                ),
            )
            assert created.secret_ref == f"secret://mcp/{created.id}"
            assert "mcp-pg-secret-value" not in created.model_dump_json()
            assert await store.get_secret(owner_a, created.id) == "mcp-pg-secret-value"
            await manager.update(
                owner_a, created.id, IntegrationUpdate(secret="mcp-pg-rotated")
            )
            assert await store.get_secret(owner_a, created.id) == "mcp-pg-rotated"
            local = await manager.register(
                owner_a,
                IntegrationCreate(
                    label="local",
                    kind=IntegrationKind.MCP_STDIO,
                    command="python",
                    args=("-m", "srv"),
                    cwd="/srv/mcp",
                ),
            )
            assert (await manager.get(owner_a, local.id)).cwd == "/srv/mcp"
            oauth = await manager.register(
                owner_a,
                IntegrationCreate(
                    label="oauth",
                    kind=IntegrationKind.MCP_HTTP,
                    endpoint="https://mcp.example.test/mcp",
                    auth_type="oauth2",
                    oauth2_flow="authorization_code",
                    oauth2_authorization_url="https://auth.example.test/authorize",
                    oauth2_token_url="https://auth.example.test/token",
                    oauth2_client_id="client-id",
                    enabled=False,
                ),
            )
            stored_oauth = await manager.get(owner_a, oauth.id)
            assert stored_oauth.oauth2_flow.value == "authorization_code"
            assert (
                stored_oauth.oauth2_authorization_url
                == "https://auth.example.test/authorize"
            )
            assert stored_oauth.has_secret is False
            assert [t.name for t in await manager.list_tools(owner_a, created.id)] == [
                "status"
            ]
            assert [
                t.effect for t in await manager.list_tools(owner_a, created.id)
            ] == [Effect.SERVER_WRITE]
            cached = await manager.list_widgets(owner_a, created.id)
            assert [w.widget_id for w in cached] == ["card"]
            assert cached[0].template_hash == template_hash("<p>{{ state }}</p>")
            assert not hasattr(cached[0], "placement")
            assert "placement" not in cached[0].model_dump(mode="json")
            stored_prompts = await manager.list_prompts(owner_a, created.id)
            assert [prompt.name for prompt in stored_prompts] == ["review"]
            assert stored_prompts[0].arguments[0].required is True
            stored_resources = await manager.list_resources(owner_a, created.id)
            assert [resource.uri for resource in stored_resources] == [
                "contained://servers"
            ]
            stored_templates = await manager.list_resource_templates(
                owner_a, created.id
            )
            assert [template.uri_template for template in stored_templates] == [
                "contained://servers/{name}"
            ]
            # Another owner cannot see it.
            assert await manager.list_integrations(owner_b) == []
            # Refresh on update keeps automatically discovered widgets and tools.
            refreshed = await manager.update(
                owner_a, created.id, IntegrationUpdate(enabled=True)
            )
            assert not hasattr(refreshed, "widget_enabled")
            assert [
                w.widget_id for w in await manager.list_widgets(owner_a, created.id)
            ] == ["card"]
            assert [t.name for t in await manager.list_tools(owner_a, created.id)] == [
                "status"
            ]
            await manager.remove(owner_a, created.id)
            await manager.remove(owner_a, local.id)
            await manager.remove(owner_a, oauth.id)
            assert await manager.list_integrations(owner_a) == []
            assert await store.get_secret(owner_a, created.id) is None
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_postgres_integration_store_round_trips_schemas_and_neutral_widgets(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn, Path("migrations"))
        engine = create_engine(postgres_dsn)
        sessions = create_sessionmaker(engine)
        try:
            cipher = ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
            store = PostgresIntegrationStore(sessions, cipher)
            owner_id = await _owner(sessions)
            input_schema = {
                "type": "object",
                "properties": {"target": {"type": "string"}},
                "required": ["target"],
            }
            output_schema = {
                "type": "object",
                "properties": {"state": {"type": "string"}},
                "required": ["state"],
            }
            manager = MCPManager(
                store,
                widget_generator=lambda integration, tool: "<p>{{ state }}</p>",
            )

            async def discover(integration, config):
                del integration, config
                return [
                    {
                        "name": "status",
                        "description": "read",
                        "inputSchema": input_schema,
                        "outputSchema": output_schema,
                    }
                ]

            async def widgets(integration, config):
                del integration, config
                return []

            manager.discover = discover
            manager.discover_widgets = widgets
            created = await manager.register(
                owner_id,
                IntegrationCreate(
                    label="monitoring",
                    kind=IntegrationKind.MCP_HTTP,
                    endpoint="https://mcp.example.test/mcp",
                ),
            )
            tools = await manager.list_tools(owner_id, created.id)
            assert [tool.input_schema for tool in tools] == [input_schema]
            assert [tool.output_schema for tool in tools] == [output_schema]
            assert tools[0].schema_hash == canonical_hash(
                {"input": input_schema, "output": output_schema}
            )
            widgets_after = await manager.list_widgets(owner_id, created.id)
            assert len(widgets_after) == 1
            widget = widgets_after[0]
            assert widget.origin is WidgetOrigin.NEUTRAL
            assert widget.tool_name == "status"
            assert widget.mode is WidgetMode.TEMPLATE
            assert widget.params_schema == output_schema
            assert widget.schema_fingerprint == canonical_hash(
                {
                    "description": "read",
                    "input": input_schema,
                    "output": output_schema,
                }
            )
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_postgres_list_tools_clamps_and_skips_legacy_rows(
    postgres_dsn: str, caplog: pytest.LogCaptureFixture
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn, Path("migrations"))
        engine = create_engine(postgres_dsn)
        sessions = create_sessionmaker(engine)
        try:
            cipher = ChatCipher({1: secrets.token_bytes(32)}, active_version=1)
            store = PostgresIntegrationStore(sessions, cipher)
            owner_a = await _owner(sessions)
            manager = MCPManager(store)

            async def discover(integration, config):
                return []

            manager.discover = discover
            created = await manager.register(
                owner_a,
                IntegrationCreate(
                    label="legacy",
                    kind=IntegrationKind.MCP_HTTP,
                    endpoint="https://mcp.example.test/mcp",
                ),
            )
            oversized = "d" * (MAX_TOOL_DESCRIPTION_CHARS + 128)
            malformed_hash = "bad\thash-SENTINEL"
            async with sessions() as session, session.begin():
                await session.execute(
                    integration_tool.insert(),
                    [
                        {
                            "integration_id": created.id,
                            "name": "legacy_ok",
                            "description": oversized,
                            "schema_hash": "a" * 64,
                            "effect": "server_read",
                            "enabled": True,
                        },
                        {
                            "integration_id": created.id,
                            "name": "legacy_bad_hash",
                            "description": "d",
                            "schema_hash": malformed_hash,
                            "effect": "server_read",
                            "enabled": True,
                        },
                        {
                            "integration_id": created.id,
                            "name": "legacy_bad_effect",
                            "description": "d",
                            "schema_hash": "b" * 64,
                            "effect": "not-an-effect",
                            "enabled": True,
                        },
                    ],
                )
            with caplog.at_level(logging.WARNING):
                tools = await store.list_tools(owner_a, created.id)
            assert [tool.name for tool in tools] == ["legacy_ok"]
            assert len(tools[0].description) == MAX_TOOL_DESCRIPTION_CHARS
            warnings = [
                record.getMessage()
                for record in caplog.records
                if "row_rejected" in record.getMessage()
            ]
            assert len(warnings) == 2
            assert all(len(message) < 300 for message in warnings)
            assert all("SENTINEL" not in message for message in warnings)
            assert all("not-an-effect" not in message for message in warnings)
            assert all("\t" not in message for message in warnings)
        finally:
            await engine.dispose()

    asyncio.run(exercise())
