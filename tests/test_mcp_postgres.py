"""Seam: Postgres-backed integration/widget store (ADR-016, FR-11)."""

from __future__ import annotations

import asyncio
import secrets
from pathlib import Path
from uuid import UUID, uuid4

from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    IntegrationCreate,
    IntegrationKind,
    IntegrationUpdate,
    template_hash,
)
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.integrations import PostgresIntegrationStore
from pda_persistence.schema import owner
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
                http_allowlist=frozenset({"mcp.example.test", "auth.example.test"}),
            )

            async def discover(integration, config):
                return [
                    {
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

            manager.discover = discover
            manager.discover_widgets = widgets
            created = await manager.register(
                owner_a,
                IntegrationCreate(
                    label="monitoring",
                    kind=IntegrationKind.MCP_HTTP,
                    endpoint="https://mcp.example.test/mcp",
                    auth_type="bearer",
                    secret="mcp-pg-secret-value",
                    widget_enabled=True,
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
            # Another owner cannot see it.
            assert await manager.list_integrations(owner_b) == []
            # Widget capability off clears widgets but keeps tools.
            await manager.update(
                owner_a, created.id, IntegrationUpdate(widget_enabled=False)
            )
            assert await manager.list_widgets(owner_a, created.id) == []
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
