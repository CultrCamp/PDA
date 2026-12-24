"""Seam: single MCP manager with per-integration widget capability (ADR-016, FR-11)."""

from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest

from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    IntegrationCreate,
    IntegrationKind,
    IntegrationMissing,
    IntegrationSource,
    IntegrationUpdate,
    MCPServerUnavailable,
    TransportKind,
)
from pda_mcp.store import InMemoryIntegrationStore

HTTP_HOST = "mcp.example.test"


def _manager() -> MCPManager:
    return MCPManager(
        InMemoryIntegrationStore(),
        command_allowlist=frozenset({"python"}),
        cwd_allowlist=frozenset({"/srv/mcp"}),
        http_allowlist=frozenset({HTTP_HOST}),
    )


def _http(label: str = "monitoring", **overrides: object) -> IntegrationCreate:
    data: dict[str, object] = {
        "label": label,
        "kind": IntegrationKind.MCP_HTTP,
        "endpoint": f"https://{HTTP_HOST}/mcp",
    }
    data.update(overrides)
    return IntegrationCreate.model_validate(data)


def _stdio(label: str = "local", **overrides: object) -> IntegrationCreate:
    data: dict[str, object] = {
        "label": label,
        "kind": IntegrationKind.MCP_STDIO,
        "command": "python",
        "args": ["-m", "synthetic_mcp"],
    }
    data.update(overrides)
    return IntegrationCreate.model_validate(data)


def test_register_discovers_tools_and_separates_data_sources_by_owner() -> None:
    async def exercise() -> None:
        manager = _manager()
        owner, other = uuid4(), uuid4()

        async def discover(integration, config):
            return [{"name": f"{integration.label}.read", "description": "read"}]

        manager.discover = discover
        created = await manager.register(owner, _http())
        assert created.source is IntegrationSource.USER
        assert created.enabled is True
        assert created.widget_enabled is False
        assert [tool.name for tool in await manager.list_tools(owner, created.id)] == [
            "monitoring.read"
        ]
        assert await manager.list_integrations(other) == []
        with pytest.raises(IntegrationMissing):
            await manager.get(other, created.id)

    asyncio.run(exercise())


def test_widget_enabled_exposes_tools_and_widgets_while_off_hides_widgets() -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()

        async def discover(integration, config):
            return [{"name": "status", "description": "read"}]

        async def widgets(integration, config):
            return [
                {
                    "widget_id": "server-card",
                    "mode": "template",
                    "template": "<p>{{ state }}</p>",
                    "placement": "inline",
                }
            ]

        manager.discover = discover
        manager.discover_widgets = widgets
        created = await manager.register(owner, _http())
        assert await manager.list_widgets(owner, created.id) == []
        enabled = await manager.update(
            owner, created.id, IntegrationUpdate(widget_enabled=True)
        )
        assert enabled.widget_enabled is True
        # Widget capability ON keeps the regular tool list too (ADR-016).
        assert [tool.name for tool in await manager.list_tools(owner, created.id)] == [
            "status"
        ]
        widgets_after = await manager.list_widgets(owner, created.id)
        assert [item.widget_id for item in widgets_after] == ["server-card"]

    asyncio.run(exercise())


def test_registration_validates_transport_allowlist_and_removal_is_isolated() -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()
        with pytest.raises(ValueError, match="command_not_allowed"):
            await manager.register(owner, _stdio(command="rm"))
        with pytest.raises(ValueError, match="endpoint_not_allowed"):
            await manager.register(
                owner, _http(endpoint="https://evil.example.test/mcp")
            )
        first = await manager.register(owner, _http("monitoring"))
        second = await manager.register(owner, _stdio("local"))
        await manager.remove(owner, first.id)
        assert [item.id for item in await manager.list_integrations(owner)] == [
            second.id
        ]
        with pytest.raises(IntegrationMissing):
            await manager.remove(owner, first.id)

    asyncio.run(exercise())


def test_disabled_integration_is_not_connected_and_fails_closed() -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()
        connected: list[str] = []

        async def discover(integration, config):
            connected.append(integration.label)
            return [{"name": "status", "description": "read"}]

        manager.discover = discover
        created = await manager.register(owner, _http(enabled=False))
        assert connected == []
        with pytest.raises(MCPServerUnavailable):
            await manager.connect(owner, created.id)
        enabled = await manager.update(
            owner, created.id, IntegrationUpdate(enabled=True)
        )
        assert enabled.enabled is True
        assert connected == ["monitoring"]

    asyncio.run(exercise())


def test_stdio_cwd_and_http_auth_secrets_are_validated() -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()
        with pytest.raises(ValueError, match="cwd_not_allowed"):
            await manager.register(owner, _stdio(cwd="/etc"))
        with pytest.raises(ValueError, match="auth_not_allowed"):
            await manager.register(owner, _stdio(auth_type="bearer", secret="x"))
        local = await manager.register(owner, _stdio(cwd="/srv/mcp"))
        assert local.cwd == "/srv/mcp"
        with pytest.raises(ValueError, match="cwd_not_allowed"):
            await manager.update(owner, local.id, IntegrationUpdate(cwd="/etc"))

        http = await manager.register(
            owner, _http(auth_type="bearer", secret="token-value")
        )
        assert http.secret_ref == f"secret://mcp/{http.id}"
        assert "token-value" not in http.model_dump_json()
        assert await manager.repository.get_secret(owner, http.id) == "token-value"
        with pytest.raises(ValueError, match="secret_required"):
            await manager.update(owner, http.id, IntegrationUpdate(clear_secret=True))
        with pytest.raises(ValueError, match="endpoint_not_allowed"):
            await manager.register(
                owner,
                _http(
                    "oauth",
                    auth_type="oauth2",
                    secret="client-secret",
                    oauth2_token_url="https://evil.example.test/token",
                    oauth2_client_id="client-id",
                ),
            )
        await manager.remove(owner, http.id)
        assert await manager.repository.get_secret(owner, http.id) is None

    asyncio.run(exercise())


def test_transport_kinds_are_distinguished() -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()
        http = await manager.register(owner, _http())
        stdio = await manager.register(owner, _stdio())
        assert http.transport is TransportKind.STREAMABLE_HTTP
        assert stdio.transport is TransportKind.STDIO
        # Duplicate labels per owner are rejected.
        with pytest.raises(ValueError, match="integration_label_conflict"):
            await manager.register(owner, _http())

    asyncio.run(exercise())
