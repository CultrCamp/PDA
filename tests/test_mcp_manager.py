"""Seam: single MCP manager with per-integration widget capability (ADR-016, FR-11)."""

from __future__ import annotations

import asyncio
import json
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx2
import pytest

from pda_mcp.manager import MCPManager
from pda_mcp.model import (
    IntegrationCreate,
    IntegrationKind,
    IntegrationMissing,
    IntegrationSource,
    IntegrationTransportDenied,
    IntegrationUpdate,
    MCPServerUnavailable,
    TransportKind,
)
from pda_mcp.oauth import pkce_challenge
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import MockMCPTransport
from pda_mcp.widgets import WidgetEngine, WidgetRequest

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
        assert not hasattr(widgets_after[0], "placement")
        assert "placement" not in widgets_after[0].model_dump(mode="json")

    asyncio.run(exercise())


def test_widget_discovery_accepts_plain_and_legacy_placement_definitions() -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()

        async def discover(integration, config):
            return [{"name": "status"}]

        async def widgets(integration, config):
            return [
                {
                    "widget_id": "plain-card",
                    "mode": "template",
                    "template": "<p>{{ state }}</p>",
                },
                {
                    "widget_id": "inline-card",
                    "mode": "template",
                    "template": "<p>{{ state }}</p>",
                    "placement": "inline",
                },
                {
                    "widget_id": "screen-card",
                    "mode": "template",
                    "template": "<p>{{ state }}</p>",
                    "placement": "screen",
                },
                {
                    "widget_id": "unknown-card",
                    "mode": "guideline",
                    "guideline": "show a card",
                    "placement": "sidebar",
                },
            ]

        manager.discover = discover
        manager.discover_widgets = widgets
        created = await manager.register(owner, _http(widget_enabled=True))
        stored = await manager.list_widgets(owner, created.id)
        assert [item.widget_id for item in stored] == [
            "plain-card",
            "inline-card",
            "screen-card",
            "unknown-card",
        ]
        for item in stored:
            assert not hasattr(item, "placement")
            assert "placement" not in item.model_dump(mode="json")
        rendered = await WidgetEngine(manager.repository).render(
            owner, WidgetRequest(widget_id="screen-card", data={"state": "ok"})
        )
        assert "<p>ok</p>" in rendered.html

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
        assert http.has_secret is True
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


def test_oauth2_authorization_code_flow_starts_completes_and_refreshes() -> None:
    async def exercise() -> None:
        token_requests: list[dict[str, list[str]]] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            form = parse_qs(request.content.decode())
            token_requests.append(form)
            if form.get("grant_type") == ["refresh_token"]:
                return httpx2.Response(
                    200,
                    json={
                        "access_token": "access-2",
                        "refresh_token": "refresh-2",
                        "expires_in": 3600,
                    },
                )
            return httpx2.Response(
                200,
                json={
                    "access_token": "access-1",
                    "refresh_token": "refresh-1",
                    "expires_in": 3600,
                },
            )

        store = InMemoryIntegrationStore()
        captured: list[str | None] = []

        def transport_factory(integration, secret):
            captured.append(secret)
            return MockMCPTransport(tools=[{"name": "status"}])

        manager = MCPManager(
            store,
            http_allowlist=frozenset({"mcp.example.test", "auth.example.test"}),
            transport_factory=transport_factory,
            oauth_http_transport=httpx2.MockTransport(handler),
        )
        owner = uuid4()
        created = await manager.register(
            owner,
            _http(
                "oauth",
                auth_type="oauth2",
                oauth2_flow="authorization_code",
                oauth2_authorization_url="https://auth.example.test/authorize",
                oauth2_token_url="https://auth.example.test/token",
                oauth2_client_id="client-id",
                oauth2_scope="mcp.read",
                secret="client-secret",
                enabled=False,
            ),
        )
        assert created.has_secret is True
        assert created.oauth2_flow.value == "authorization_code"

        redirect_uri = "https://app.example.test/api/v1/integrations/oauth/callback"
        authorization_url = await manager.start_oauth(owner, created.id, redirect_uri)
        query = parse_qs(urlsplit(authorization_url).query)
        assert query["response_type"] == ["code"]
        assert query["client_id"] == ["client-id"]
        assert query["redirect_uri"] == [redirect_uri]
        assert query["code_challenge_method"] == ["S256"]
        assert query["scope"] == ["mcp.read"]
        state = query["state"][0]
        verifier_challenge = query["code_challenge"][0]
        assert verifier_challenge

        with pytest.raises(IntegrationTransportDenied, match="oauth_state_invalid"):
            await manager.complete_oauth(owner, "unknown-state", "code-1")

        completed = await manager.complete_oauth(owner, state, "code-1")
        assert completed.has_secret is True
        first_request = token_requests[0]
        assert first_request["grant_type"] == ["authorization_code"]
        assert first_request["code"] == ["code-1"]
        assert first_request["redirect_uri"] == [redirect_uri]
        assert pkce_challenge(first_request["code_verifier"][0]) == verifier_challenge
        assert first_request["client_secret"] == ["client-secret"]
        blob = json.loads(await store.get_secret(owner, created.id) or "{}")
        assert blob["access_token"] == "access-1"
        assert blob["refresh_token"] == "refresh-1"
        assert blob["client_secret"] == "client-secret"

        # Expired access token is refreshed and persisted before the transport is built.
        blob["expires_at"] = 0
        await store.set_secret(owner, created.id, json.dumps(blob))
        refreshed_integration = await manager.get(owner, created.id)
        await manager.discover(refreshed_integration, {})
        assert token_requests[-1]["grant_type"] == ["refresh_token"]
        assert token_requests[-1]["refresh_token"] == ["refresh-1"]
        refreshed_blob = json.loads(await store.get_secret(owner, created.id) or "{}")
        assert refreshed_blob["access_token"] == "access-2"
        assert refreshed_blob["refresh_token"] == "refresh-2"
        assert json.loads(captured[-1] or "{}")["access_token"] == "access-2"

    asyncio.run(exercise())


def test_secret_rotation_rolls_back_when_integration_update_fails() -> None:
    class FailingUpdateStore(InMemoryIntegrationStore):
        fail_update = False

        async def update_integration(self, integration):
            if self.fail_update:
                raise RuntimeError("update_failed")
            return await super().update_integration(integration)

    async def exercise() -> None:
        store = FailingUpdateStore()
        manager = MCPManager(
            store,
            http_allowlist=frozenset({HTTP_HOST}),
        )
        owner = uuid4()
        created = await manager.register(
            owner, _http(auth_type="bearer", secret="old-secret")
        )
        store.fail_update = True
        with pytest.raises(RuntimeError, match="update_failed"):
            await manager.update(
                owner, created.id, IntegrationUpdate(secret="new-secret")
            )
        assert await store.get_secret(owner, created.id) == "old-secret"
        current = await manager.get(owner, created.id)
        assert current.secret_ref == created.secret_ref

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
