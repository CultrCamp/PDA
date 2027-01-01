"""Seam: single MCP manager with per-integration widget capability (ADR-016, FR-11)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping
from datetime import timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx2
import pytest
from pydantic import JsonValue, ValidationError

from pda_mcp.catalog import build_owner_tools
from pda_mcp.manager import MCPManager, ToolDisabled
from pda_mcp.model import (
    MAX_TOOL_DESCRIPTION_CHARS,
    MAX_TOOL_SCHEMA_HASH_CHARS,
    Integration,
    IntegrationCreate,
    IntegrationKind,
    IntegrationMissing,
    IntegrationSource,
    IntegrationTool,
    IntegrationTransportDenied,
    IntegrationUpdate,
    MCPServerUnavailable,
    OAuth2Flow,
    ToolSpec,
    TransportKind,
    canonical_hash,
)
from pda_mcp.oauth import pkce_challenge
from pda_mcp.protocol import PDA_META_TOOL_EFFECT
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import (
    MockMCPTransport,
    StreamableHttpTransport,
    TransportUnavailable,
)
from pda_mcp.widgets import WidgetEngine, WidgetRequest
from pda_notifications.channels.safe_destination import SafeDestinationValidator
from pda_persistence.integrations import IntegrationUnavailable
from pda_persistence.tools import MemoryToolStore
from pda_providers.llm import LLMToolCall
from pda_security.safe_destination import UnsafeDestinationError
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    Principal,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolError,
    ToolRegistry,
    Trace,
)
from pda_worker.chat_tools import build_chat_tool_session, tool_alias

HTTP_HOST = "mcp.example.test"


def _public_validator() -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del host, port
        return {"93.184.216.34"}

    return SafeDestinationValidator(resolve_ips=resolve)


def _mapped_validator(mapping: dict[str, set[str]]) -> SafeDestinationValidator:
    async def resolve(host: str, port: int) -> set[str]:
        del port
        return set(mapping.get(host, {"93.184.216.34"}))

    return SafeDestinationValidator(resolve_ips=resolve)


def _manager() -> MCPManager:
    return MCPManager(
        InMemoryIntegrationStore(),
        command_allowlist=frozenset({"python"}),
        cwd_allowlist=frozenset({"/srv/mcp"}),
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


def test_tool_models_reject_oversized_and_malformed_metadata() -> None:
    integration_id = uuid4()
    oversized_description = "x" * (MAX_TOOL_DESCRIPTION_CHARS + 1)
    oversized_hash = "a" * (MAX_TOOL_SCHEMA_HASH_CHARS + 1)

    with pytest.raises(ValidationError):
        IntegrationTool(
            input_schema={"type": "object"},
            integration_id=integration_id,
            name="status",
            description=oversized_description,
        )
    with pytest.raises(ValidationError):
        ToolSpec(name="status", description=oversized_description)
    with pytest.raises(ValidationError):
        IntegrationTool(
            input_schema={"type": "object"},
            integration_id=integration_id,
            name="status",
            schema_hash=oversized_hash,
        )
    with pytest.raises(ValidationError):
        ToolSpec(name="status", schema_hash=oversized_hash)
    for bad_hash in ("hash 1", "hash\t1", "hash\n1", "hash\x001", "해시"):
        with pytest.raises(ValidationError):
            IntegrationTool(
                input_schema={"type": "object"},
                integration_id=integration_id,
                name="status",
                schema_hash=bad_hash,
            )
        with pytest.raises(ValidationError):
            ToolSpec(name="status", schema_hash=bad_hash)

    boundary = IntegrationTool(
        input_schema={"type": "object"},
        integration_id=integration_id,
        name="status",
        description="x" * MAX_TOOL_DESCRIPTION_CHARS,
        schema_hash="a" * MAX_TOOL_SCHEMA_HASH_CHARS,
    )
    assert len(boundary.description) == MAX_TOOL_DESCRIPTION_CHARS
    assert len(boundary.schema_hash) == MAX_TOOL_SCHEMA_HASH_CHARS


def test_refresh_validates_input_schema_ignores_mcp_schema_hash_and_bounds_warnings(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()

        async def discover(integration, config):
            return [
                {
                    "inputSchema": {
                        "type": "object",
                        "properties": {"query": {"type": "string"}},
                    },
                    "name": "ok",
                    "description": "d" * 20000,
                    "schema_hash": "forged-hash",
                },
                {
                    "inputSchema": {"type": "object"},
                    "name": "missing_output_ok",
                    "description": 42,
                },
                {
                    "name": "no_schema",
                    "description": "x",
                },
                {
                    "inputSchema": {
                        "type": "object",
                        "properties": {"resource_id": {"type": "string"}},
                    },
                    "name": "reserved_property",
                },
                {
                    "inputSchema": {
                        "type": "object",
                        "$ref": "https://evil.example/schema.json",
                    },
                    "name": "remote_ref",
                },
                {
                    "inputSchema": {"type": "object"},
                    "name": "bad\nname",
                },
                {
                    "inputSchema": {"type": "object"},
                    "name": "x" * 500,
                },
            ]

        manager.discover = discover
        with caplog.at_level(logging.WARNING):
            created = await manager.register(owner, _http())
        stored = {
            tool.name: tool for tool in await manager.list_tools(owner, created.id)
        }
        assert set(stored) == {
            "ok",
            "missing_output_ok",
            "no_schema",
            "remote_ref",
        }
        # A missing schema defaults to an open object schema; a schema with
        # constructs we do not implement is stored as sent (ADR-017).
        assert stored["no_schema"].input_schema == {"type": "object"}
        assert stored["remote_ref"].input_schema == {
            "type": "object",
            "$ref": "https://evil.example/schema.json",
        }
        assert len(stored["ok"].description) == MAX_TOOL_DESCRIPTION_CHARS
        assert stored["ok"].schema_hash == canonical_hash(
            {
                "input": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                },
                "output": None,
            }
        )
        assert stored["ok"].schema_hash != "forged-hash"
        assert stored["ok"].input_schema == {
            "type": "object",
            "properties": {"query": {"type": "string"}},
        }
        assert stored["ok"].output_schema is None
        assert stored["missing_output_ok"].description == ""
        assert stored["missing_output_ok"].schema_hash == canonical_hash(
            {"input": {"type": "object"}, "output": None}
        )
        warnings = [
            record.getMessage()
            for record in caplog.records
            if record.levelno == logging.WARNING
        ]
        assert len(warnings) == 3
        assert all(len(message) < 256 for message in warnings)
        assert all("\n" not in message for message in warnings)
        assert all("forged-hash" not in message for message in warnings)
        assert all("evil.example" not in message for message in warnings)
        assert all("x" * 500 not in message for message in warnings)

    asyncio.run(exercise())


def test_register_discovers_tools_and_separates_data_sources_by_owner() -> None:
    async def exercise() -> None:
        manager = _manager()
        owner, other = uuid4(), uuid4()

        async def discover(integration, config):
            return [
                {
                    "inputSchema": {"type": "object"},
                    "name": f"{integration.label}.read",
                    "description": "read",
                }
            ]

        manager.discover = discover
        created = await manager.register(owner, _http())
        assert created.source is IntegrationSource.USER
        assert created.enabled is True
        assert not hasattr(created, "widget_enabled")
        assert [tool.name for tool in await manager.list_tools(owner, created.id)] == [
            "monitoring.read"
        ]
        assert await manager.list_integrations(other) == []
        with pytest.raises(IntegrationMissing):
            await manager.get(other, created.id)

    asyncio.run(exercise())


def test_widgets_are_discovered_automatically_without_capability_option() -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()

        async def discover(integration, config):
            return [
                {
                    "inputSchema": {"type": "object"},
                    "name": "status",
                    "description": "read",
                }
            ]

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
        assert not hasattr(created, "widget_enabled")
        # Widgets are discovered automatically on registration; tools stay listed.
        assert [tool.name for tool in await manager.list_tools(owner, created.id)] == [
            "status"
        ]
        widgets_after = await manager.list_widgets(owner, created.id)
        assert [item.widget_id for item in widgets_after] == ["server-card"]
        assert not hasattr(widgets_after[0], "placement")
        assert "placement" not in widgets_after[0].model_dump(mode="json")
        with pytest.raises(ValidationError):
            IntegrationUpdate(widget_enabled=True)
        with pytest.raises(ValidationError):
            _http(widget_enabled=True)

    asyncio.run(exercise())


def test_widget_discovery_failure_or_unsupported_does_not_block_registration(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()

        async def discover(integration, config):
            return [{"inputSchema": {"type": "object"}, "name": "status"}]

        async def failing_widgets(integration, config):
            raise RuntimeError("widgets/list unsupported")

        manager.discover = discover
        manager.discover_widgets = failing_widgets
        with caplog.at_level(logging.INFO):
            created = await manager.register(owner, _http("failing"))
        assert [tool.name for tool in await manager.list_tools(owner, created.id)] == [
            "status"
        ]
        assert await manager.list_widgets(owner, created.id) == []
        assert any(
            "mcp_widget_discovery_unavailable" in record.getMessage()
            for record in caplog.records
        )

        async def mixed_widgets(integration, config):
            return [
                {"widget_id": "good-card", "mode": "template", "template": "<p>ok</p>"},
                {"widget_id": "bad-card", "mode": "template"},
                {"widget_id": "bad id!", "mode": "template", "template": "<p>x</p>"},
            ]

        manager.discover_widgets = mixed_widgets
        with caplog.at_level(logging.WARNING):
            second = await manager.register(owner, _http("mixed"))
        assert [
            item.widget_id for item in await manager.list_widgets(owner, second.id)
        ] == ["good-card"]
        warnings = [
            record.getMessage()
            for record in caplog.records
            if "mcp_widget_definition_rejected" in record.getMessage()
        ]
        assert len(warnings) == 2
        assert all(len(message) < 256 for message in warnings)

    asyncio.run(exercise())


def test_widget_discovery_accepts_plain_and_legacy_placement_definitions() -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()

        async def discover(integration, config):
            return [{"inputSchema": {"type": "object"}, "name": "status"}]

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
        created = await manager.register(owner, _http())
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


def test_registration_validates_stdio_allowlist_and_removal_is_isolated() -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()
        with pytest.raises(ValueError, match="command_not_allowed"):
            await manager.register(owner, _stdio(command="rm"))
        with pytest.raises(ValueError, match="endpoint_not_allowed"):
            await manager.register(
                owner, _http(endpoint="http://evil.example.test/mcp")
            )
        arbitrary = await manager.register(
            owner, _http("arbitrary", endpoint="https://other.example.test/mcp")
        )
        assert arbitrary.endpoint == "https://other.example.test/mcp"
        await manager.remove(owner, arbitrary.id)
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
            return [
                {
                    "inputSchema": {"type": "object"},
                    "name": "status",
                    "description": "read",
                }
            ]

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


def test_refresh_failure_logs_underlying_transport_code(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        manager = _manager()
        owner = uuid4()

        async def discover(integration, config):
            del integration, config
            raise TransportUnavailable(
                "endpoint_not_allowed"
            ) from UnsafeDestinationError("metadata_blocked")

        manager.discover = discover
        with (
            caplog.at_level(logging.WARNING, logger="pda_mcp.manager"),
            pytest.raises(MCPServerUnavailable, match="discovery_failed"),
        ):
            await manager.register(owner, _http("blocked"))
        messages = [record.getMessage() for record in caplog.records]
        assert any(
            "blocked refresh failed" in message
            and "code=endpoint_not_allowed" in message
            and "cause=metadata_blocked" in message
            for message in messages
        )

    asyncio.run(exercise())


def test_stdio_cwd_and_http_auth_secrets_are_validated(tmp_path) -> None:
    async def exercise() -> None:
        allowed = tmp_path / "srv"
        allowed.mkdir()
        subdir = allowed / "sub"
        subdir.mkdir()
        store = InMemoryIntegrationStore()
        manager = MCPManager(
            store,
            command_allowlist=frozenset({"python"}),
            cwd_allowlist=frozenset({str(allowed)}),
        )
        owner = uuid4()
        with pytest.raises(ValueError, match="cwd_not_allowed"):
            await manager.register(owner, _stdio(cwd=str(tmp_path / "etc")))
        with pytest.raises(ValueError, match="auth_not_allowed"):
            await manager.register(owner, _stdio(auth_type="bearer", secret="x"))
        local = await manager.register(owner, _stdio(cwd=str(subdir)))
        assert local.cwd == str(subdir)
        with pytest.raises(ValueError, match="cwd_not_allowed"):
            await manager.update(
                owner, local.id, IntegrationUpdate(cwd=str(tmp_path / "etc"))
            )

        http = await manager.register(
            owner, _http(auth_type="bearer", secret="token-value")
        )
        assert http.secret_ref == f"secret://mcp/{http.id}"
        assert http.has_secret is True
        assert "token-value" not in http.model_dump_json()
        assert await manager.repository.get_secret(owner, http.id) == "token-value"
        with pytest.raises(ValueError, match="secret_required"):
            await manager.update(owner, http.id, IntegrationUpdate(clear_secret=True))
        oauth = await manager.register(
            owner,
            _http(
                "oauth",
                auth_type="oauth2",
                secret="client-secret",
                oauth2_token_url="https://auth.example.test/token",
                oauth2_client_id="client-id",
            ),
        )
        assert oauth.oauth2_token_url == "https://auth.example.test/token"
        await manager.remove(owner, http.id)
        assert await manager.repository.get_secret(owner, http.id) is None

    asyncio.run(exercise())


def test_oauth2_auto_discovers_metadata_and_registers_client_credentials() -> None:
    async def exercise() -> None:
        requests: list[tuple[str, str, bytes]] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            requests.append((request.method, str(request.url), request.content))
            url = str(request.url)
            if request.method == "POST" and url == f"https://{HTTP_HOST}/mcp":
                return httpx2.Response(
                    401,
                    headers={
                        "WWW-Authenticate": (
                            'Bearer resource_metadata="https://'
                            f"{HTTP_HOST}/.well-known/oauth-protected-resource/mcp"
                            '", scope="mcp.read"'
                        )
                    },
                )
            if url == f"https://{HTTP_HOST}/.well-known/oauth-protected-resource/mcp":
                return httpx2.Response(
                    200,
                    json={
                        "resource": f"https://{HTTP_HOST}/mcp",
                        "authorization_servers": ["https://auth.example.test"],
                        "scopes_supported": ["mcp.read", "mcp.write"],
                    },
                )
            if (
                url
                == "https://auth.example.test/.well-known/oauth-authorization-server"
            ):
                return httpx2.Response(
                    200,
                    json={
                        "issuer": "https://auth.example.test",
                        "token_endpoint": "https://auth.example.test/token",
                        "registration_endpoint": "https://auth.example.test/register",
                        "grant_types_supported": ["client_credentials"],
                        "authorization_response_iss_parameter_supported": True,
                    },
                )
            if url == "https://auth.example.test/register":
                return httpx2.Response(
                    201,
                    json={"client_id": "auto-client", "client_secret": "auto-secret"},
                )
            return httpx2.Response(404)

        captured: list[tuple[Integration, str | None]] = []

        def transport_factory(integration, secret):
            captured.append((integration, secret))
            return MockMCPTransport(tools=[{"name": "status"}])

        store = InMemoryIntegrationStore()
        manager = MCPManager(
            store,
            transport_factory=transport_factory,
            oauth_http_transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
        )
        owner = uuid4()
        created = await manager.register(owner, _http("auto-oauth", auth_type="oauth2"))
        assert created.oauth2_token_url == "https://auth.example.test/token"
        assert created.oauth2_authorization_url is None
        assert created.oauth2_client_id == "auto-client"
        assert created.oauth2_scope == "mcp.read"
        assert created.oauth2_flow is OAuth2Flow.CLIENT_CREDENTIALS
        assert created.has_secret is True
        assert await store.get_secret(owner, created.id) == "auto-secret"
        assert captured[-1][0].oauth2_client_id == "auto-client"
        assert captured[-1][1] == "auto-secret"
        assert [tool.name for tool in await manager.list_tools(owner, created.id)] == [
            "status"
        ]

        registration = [
            json.loads(content)
            for method, url, content in requests
            if method == "POST" and url == "https://auth.example.test/register"
        ]
        assert registration == [
            {
                "client_name": "PDA",
                "grant_types": ["client_credentials"],
                "token_endpoint_auth_method": "client_secret_post",
                "scope": "mcp.read",
            }
        ]

    asyncio.run(exercise())


def test_oauth2_auto_switches_to_authorization_code_and_registers_at_start() -> None:
    async def exercise() -> None:
        requests: list[tuple[str, str, bytes]] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            requests.append((request.method, str(request.url), request.content))
            url = str(request.url)
            if request.method == "POST" and url == f"https://{HTTP_HOST}/mcp":
                return httpx2.Response(
                    401,
                    headers={
                        "WWW-Authenticate": (
                            'Bearer resource_metadata="https://'
                            f"{HTTP_HOST}/.well-known/oauth-protected-resource/mcp"
                            '"'
                        )
                    },
                )
            if url == f"https://{HTTP_HOST}/.well-known/oauth-protected-resource/mcp":
                return httpx2.Response(
                    200,
                    json={
                        "resource": f"https://{HTTP_HOST}/mcp",
                        "authorization_servers": ["https://auth.example.test"],
                        "scopes_supported": ["mcp.read"],
                    },
                )
            if (
                url
                == "https://auth.example.test/.well-known/oauth-authorization-server"
            ):
                return httpx2.Response(
                    200,
                    json={
                        "issuer": "https://auth.example.test",
                        "authorization_endpoint": "https://auth.example.test/authorize",
                        "token_endpoint": "https://auth.example.test/token",
                        "registration_endpoint": "https://auth.example.test/register",
                        "grant_types_supported": [
                            "authorization_code",
                            "refresh_token",
                        ],
                        "authorization_response_iss_parameter_supported": True,
                    },
                )
            if url == "https://auth.example.test/register":
                return httpx2.Response(
                    201,
                    json={
                        "client_id": "auto-code-client",
                        "client_secret": "auto-code-secret",
                    },
                )
            if url == "https://auth.example.test/token":
                return httpx2.Response(
                    200,
                    json={
                        "access_token": "access-1",
                        "refresh_token": "refresh-1",
                        "expires_in": 3600,
                    },
                )
            return httpx2.Response(404)

        store = InMemoryIntegrationStore()
        manager = MCPManager(
            store,
            transport_factory=lambda integration, secret: MockMCPTransport(
                tools=[{"name": "status"}]
            ),
            oauth_http_transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
        )
        owner = uuid4()
        created = await manager.register(
            owner,
            _http(
                "auto-code",
                auth_type="oauth2",
                oauth2_flow="client_credentials",
                enabled=False,
            ),
        )
        redirect_uri = "https://app.example.test/api/v1/integrations/oauth/callback"
        authorization_url = await manager.start_oauth(owner, created.id, redirect_uri)
        query = parse_qs(urlsplit(authorization_url).query)
        assert query["response_type"] == ["code"]
        assert query["client_id"] == ["auto-code-client"]
        assert query["redirect_uri"] == [redirect_uri]
        assert query["code_challenge_method"] == ["S256"]
        assert query["scope"] == ["mcp.read"]
        assert query["resource"] == [f"https://{HTTP_HOST}/mcp"]

        registration = [
            json.loads(content)
            for method, url, content in requests
            if method == "POST" and url == "https://auth.example.test/register"
        ]
        assert registration == [
            {
                "client_name": "PDA",
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
                "application_type": "web",
                "scope": "mcp.read",
            }
        ]
        stored = await manager.get(owner, created.id)
        assert stored.oauth2_flow is OAuth2Flow.AUTHORIZATION_CODE
        assert stored.oauth2_authorization_url == "https://auth.example.test/authorize"
        assert stored.oauth2_token_url == "https://auth.example.test/token"
        assert stored.oauth2_client_id == "auto-code-client"
        assert stored.oauth2_scope == "mcp.read"
        blob = json.loads(await store.get_secret(owner, created.id) or "{}")
        assert blob["client_secret"] == "auto-code-secret"

        state = query["state"][0]
        with pytest.raises(IntegrationTransportDenied, match="oauth_state_invalid"):
            await manager.complete_oauth(
                owner,
                state,
                "code-1",
                issuer_claim="https://attacker.example.test",
            )
        assert not any(
            method == "POST" and url == "https://auth.example.test/token"
            for method, url, _ in requests
        )

        authorization_url = await manager.start_oauth(owner, created.id, redirect_uri)
        query = parse_qs(urlsplit(authorization_url).query)
        completed = await manager.complete_oauth(
            owner,
            query["state"][0],
            "code-1",
            issuer_claim="https://auth.example.test",
        )
        assert completed.has_secret is True
        token_request = [
            request
            for request in requests
            if request[0] == "POST" and request[1] == "https://auth.example.test/token"
        ][-1]
        form = parse_qs(token_request[2].decode())
        assert form["grant_type"] == ["authorization_code"]
        assert form["client_id"] == ["auto-code-client"]
        assert form["client_secret"] == ["auto-code-secret"]
        assert form["resource"] == [f"https://{HTTP_HOST}/mcp"]
        assert pkce_challenge(form["code_verifier"][0]) == query["code_challenge"][0]
        final_blob = json.loads(await store.get_secret(owner, created.id) or "{}")
        assert final_blob["access_token"] == "access-1"
        assert final_blob["refresh_token"] == "refresh-1"

    asyncio.run(exercise())


def test_oauth2_cimd_uses_client_metadata_url_before_dynamic_registration() -> None:
    async def exercise() -> None:
        requests: list[tuple[str, str, bytes]] = []
        metadata_url = (
            "https://app.example.test/api/v1/integrations/oauth/client-metadata"
        )

        async def handler(request: httpx2.Request) -> httpx2.Response:
            requests.append((request.method, str(request.url), request.content))
            url = str(request.url)
            if request.method == "POST" and url == f"https://{HTTP_HOST}/mcp":
                return httpx2.Response(
                    401,
                    headers={
                        "WWW-Authenticate": (
                            'Bearer resource_metadata="https://'
                            f"{HTTP_HOST}/.well-known/oauth-protected-resource/mcp"
                            '"'
                        )
                    },
                )
            if url == f"https://{HTTP_HOST}/.well-known/oauth-protected-resource/mcp":
                return httpx2.Response(
                    200,
                    json={
                        "resource": f"https://{HTTP_HOST}/mcp",
                        "authorization_servers": ["https://auth.example.test"],
                        "scopes_supported": ["mcp.read"],
                    },
                )
            if (
                url
                == "https://auth.example.test/.well-known/oauth-authorization-server"
            ):
                return httpx2.Response(
                    200,
                    json={
                        "issuer": "https://auth.example.test",
                        "authorization_endpoint": "https://auth.example.test/authorize",
                        "token_endpoint": "https://auth.example.test/token",
                        "registration_endpoint": "https://auth.example.test/register",
                        "grant_types_supported": ["authorization_code"],
                        "client_id_metadata_document_supported": True,
                        "authorization_response_iss_parameter_supported": True,
                    },
                )
            if url == "https://auth.example.test/token":
                return httpx2.Response(
                    200,
                    json={
                        "access_token": "access-cimd",
                        "refresh_token": "refresh-cimd",
                        "expires_in": 3600,
                    },
                )
            return httpx2.Response(404)

        store = InMemoryIntegrationStore()
        manager = MCPManager(
            store,
            transport_factory=lambda integration, secret: MockMCPTransport(
                tools=[{"name": "status"}]
            ),
            oauth_http_transport=httpx2.MockTransport(handler),
            client_metadata_url=metadata_url,
            validator=_public_validator(),
        )
        owner = uuid4()
        created = await manager.register(
            owner,
            _http(
                "cimd",
                auth_type="oauth2",
                oauth2_flow="authorization_code",
                enabled=False,
            ),
        )
        assert created.oauth2_client_id == metadata_url
        redirect_uri = "https://app.example.test/api/v1/integrations/oauth/callback"
        authorization_url = await manager.start_oauth(owner, created.id, redirect_uri)
        query = parse_qs(urlsplit(authorization_url).query)
        assert query["client_id"] == [metadata_url]
        assert not any(
            url == "https://auth.example.test/register" for _, url, _ in requests
        )
        stored = await manager.get(owner, created.id)
        assert stored.oauth2_client_id == metadata_url
        assert stored.has_secret is False

        await manager.complete_oauth(
            owner,
            query["state"][0],
            "code-cimd",
            issuer_claim="https://auth.example.test",
        )
        token_request = [
            request
            for request in requests
            if request[0] == "POST" and request[1] == "https://auth.example.test/token"
        ][-1]
        form = parse_qs(token_request[2].decode())
        assert form["client_id"] == [metadata_url]
        assert "client_secret" not in form
        assert form["resource"] == [f"https://{HTTP_HOST}/mcp"]

    asyncio.run(exercise())


def test_oauth2_scope_only_blank_triggers_discovery_on_register() -> None:
    async def exercise() -> None:
        seen: list[str] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            url = str(request.url)
            seen.append(url)
            if request.method == "POST" and url == f"https://{HTTP_HOST}/mcp":
                return httpx2.Response(
                    401,
                    headers={
                        "WWW-Authenticate": (
                            'Bearer resource_metadata="https://'
                            f"{HTTP_HOST}/.well-known/oauth-protected-resource/mcp"
                            '", scope="mcp.read"'
                        )
                    },
                )
            if url == f"https://{HTTP_HOST}/.well-known/oauth-protected-resource/mcp":
                return httpx2.Response(
                    200,
                    json={
                        "resource": f"https://{HTTP_HOST}/mcp",
                        "authorization_servers": ["https://auth.example.test"],
                        "scopes_supported": ["mcp.read"],
                    },
                )
            if (
                url
                == "https://auth.example.test/.well-known/oauth-authorization-server"
            ):
                return httpx2.Response(
                    200,
                    json={
                        "issuer": "https://auth.example.test",
                        "authorization_endpoint": "https://auth.example.test/authorize",
                        "token_endpoint": "https://auth.example.test/token",
                        "grant_types_supported": [
                            "authorization_code",
                            "refresh_token",
                        ],
                    },
                )
            return httpx2.Response(404)

        store = InMemoryIntegrationStore()
        manager = MCPManager(
            store,
            transport_factory=lambda integration, secret: MockMCPTransport(
                tools=[{"name": "status"}]
            ),
            oauth_http_transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
        )
        owner = uuid4()
        created = await manager.register(
            owner,
            _http(
                "manual-scope",
                auth_type="oauth2",
                oauth2_flow="authorization_code",
                oauth2_authorization_url="https://auth.example.test/authorize",
                oauth2_token_url="https://auth.example.test/token",
                oauth2_client_id="client-id",
                enabled=False,
            ),
        )
        assert created.oauth2_scope == "mcp.read"
        assert created.config_schema["oauth_discovery"] == {
            "issuer": "https://auth.example.test",
            "issuer_required": False,
        }
        assert f"https://{HTTP_HOST}/mcp" in seen

    asyncio.run(exercise())


def test_manual_authorization_code_start_verifies_discovered_issuer() -> None:
    async def exercise() -> None:
        async def handler(request: httpx2.Request) -> httpx2.Response:
            url = str(request.url)
            if request.method == "POST" and url == f"https://{HTTP_HOST}/mcp":
                return httpx2.Response(
                    401,
                    headers={
                        "WWW-Authenticate": (
                            'Bearer resource_metadata="https://'
                            f"{HTTP_HOST}/.well-known/oauth-protected-resource/mcp"
                            '"'
                        )
                    },
                )
            if url == f"https://{HTTP_HOST}/.well-known/oauth-protected-resource/mcp":
                return httpx2.Response(
                    200,
                    json={
                        "resource": f"https://{HTTP_HOST}/mcp",
                        "authorization_servers": ["https://auth.example.test"],
                    },
                )
            if (
                url
                == "https://auth.example.test/.well-known/oauth-authorization-server"
            ):
                return httpx2.Response(
                    200,
                    json={
                        "issuer": "https://auth.example.test",
                        "authorization_endpoint": "https://auth.example.test/authorize",
                        "token_endpoint": "https://auth.example.test/token",
                        "grant_types_supported": ["authorization_code"],
                        "authorization_response_iss_parameter_supported": True,
                    },
                )
            if url == "https://auth.example.test/token":
                return httpx2.Response(
                    200,
                    json={
                        "access_token": "access-1",
                        "refresh_token": "refresh-1",
                        "expires_in": 3600,
                    },
                )
            return httpx2.Response(404)

        store = InMemoryIntegrationStore()
        manager = MCPManager(
            store,
            transport_factory=lambda integration, secret: MockMCPTransport(tools=[]),
            oauth_http_transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
        )
        owner = uuid4()
        created = await manager.register(
            owner,
            _http(
                "manual-issuer",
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
        assert created.config_schema.get("oauth_discovery") is None
        redirect_uri = "https://app.example.test/api/v1/integrations/oauth/callback"
        authorization_url = await manager.start_oauth(owner, created.id, redirect_uri)
        state = parse_qs(urlsplit(authorization_url).query)["state"][0]
        stored = await manager.get(owner, created.id)
        assert stored.config_schema["oauth_discovery"] == {
            "issuer": "https://auth.example.test",
            "issuer_required": True,
        }
        with pytest.raises(IntegrationTransportDenied, match="oauth_state_invalid"):
            await manager.complete_oauth(
                owner, state, "code-1", issuer_claim="https://attacker.example.test"
            )

        authorization_url = await manager.start_oauth(owner, created.id, redirect_uri)
        state = parse_qs(urlsplit(authorization_url).query)["state"][0]
        with pytest.raises(IntegrationTransportDenied, match="oauth_state_invalid"):
            await manager.complete_oauth(owner, state, "code-1")

        authorization_url = await manager.start_oauth(owner, created.id, redirect_uri)
        state = parse_qs(urlsplit(authorization_url).query)["state"][0]
        completed = await manager.complete_oauth(
            owner, state, "code-1", issuer_claim="https://auth.example.test"
        )
        assert completed.has_secret is True

    asyncio.run(exercise())


def test_oauth2_authorization_code_flow_starts_completes_and_refreshes() -> None:
    async def exercise() -> None:
        token_requests: list[dict[str, list[str]]] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            if str(request.url) != "https://auth.example.test/token":
                return httpx2.Response(404)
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
            transport_factory=transport_factory,
            oauth_http_transport=httpx2.MockTransport(handler),
            validator=_public_validator(),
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


def test_oauth_token_exchange_and_refresh_reject_metadata_resolution() -> None:
    async def exercise() -> None:
        token_requests: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            if str(request.url) != "https://auth.example.test/token":
                return httpx2.Response(404)
            token_requests.append(request)
            return httpx2.Response(
                200,
                json={
                    "access_token": "access-1",
                    "refresh_token": "refresh-1",
                    "expires_in": 3600,
                },
            )

        store = InMemoryIntegrationStore()
        manager = MCPManager(
            store,
            transport_factory=lambda integration, secret: MockMCPTransport(
                tools=[{"name": "status"}]
            ),
            oauth_http_transport=httpx2.MockTransport(handler),
            validator=_mapped_validator({"auth.example.test": {"169.254.169.254"}}),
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
                secret="client-secret",
                enabled=False,
            ),
        )
        redirect_uri = "https://app.example.test/api/v1/integrations/oauth/callback"
        authorization_url = await manager.start_oauth(owner, created.id, redirect_uri)
        state = parse_qs(urlsplit(authorization_url).query)["state"][0]
        with pytest.raises(IntegrationTransportDenied, match="oauth_exchange_failed"):
            await manager.complete_oauth(owner, state, "code-1")
        assert token_requests == []

        blob = {
            "access_token": "expired",
            "refresh_token": "refresh-1",
            "client_secret": "client-secret",
            "expires_at": 0,
        }
        await store.set_secret(owner, created.id, json.dumps(blob))
        refreshed_integration = await manager.get(owner, created.id)
        with pytest.raises(MCPServerUnavailable, match="oauth_token_refresh_failed"):
            await manager.discover(refreshed_integration, {})
        assert token_requests == []

    asyncio.run(exercise())


def test_oauth_token_exchange_and_refresh_allow_private_resolution() -> None:
    async def exercise() -> None:
        token_requests: list[httpx2.Request] = []

        async def handler(request: httpx2.Request) -> httpx2.Response:
            if not str(request.url).endswith("/token"):
                return httpx2.Response(404)
            token_requests.append(request)
            return httpx2.Response(
                200,
                json={
                    "access_token": f"access-{len(token_requests)}",
                    "refresh_token": f"refresh-{len(token_requests)}",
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
            transport_factory=transport_factory,
            oauth_http_transport=httpx2.MockTransport(handler),
            validator=_mapped_validator({"auth.example.test": {"192.168.1.50"}}),
        )
        owner = uuid4()
        created = await manager.register(
            owner,
            _http(
                "private-oauth",
                auth_type="oauth2",
                oauth2_flow="authorization_code",
                oauth2_authorization_url="https://auth.example.test/authorize",
                oauth2_token_url="https://auth.example.test/token",
                oauth2_client_id="client-id",
                secret="client-secret",
                enabled=False,
            ),
        )
        redirect_uri = "https://app.example.test/api/v1/integrations/oauth/callback"
        authorization_url = await manager.start_oauth(owner, created.id, redirect_uri)
        state = parse_qs(urlsplit(authorization_url).query)["state"][0]
        completed = await manager.complete_oauth(owner, state, "code-1")
        assert completed.has_secret is True
        assert str(token_requests[0].url) == "https://auth.example.test/token"
        blob = json.loads(await store.get_secret(owner, created.id) or "{}")
        assert blob["access_token"] == "access-1"

        blob["expires_at"] = 0
        await store.set_secret(owner, created.id, json.dumps(blob))
        refreshed_integration = await manager.get(owner, created.id)
        await manager.discover(refreshed_integration, {})
        assert len(token_requests) == 2
        refreshed_blob = json.loads(await store.get_secret(owner, created.id) or "{}")
        assert refreshed_blob["access_token"] == "access-2"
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


class _TrackingTransport(MockMCPTransport):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.calls: list[str] = []

    async def call_tool(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, object]:
        self.calls.append(name)
        return await super().call_tool(name, arguments)


def _agent_principal(owner) -> Principal:
    return Principal(
        owner_id=owner,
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


def test_integration_tool_default_effect_is_fail_closed() -> None:
    tool = IntegrationTool(
        input_schema={"type": "object"}, integration_id=uuid4(), name="status"
    )
    assert tool.effect is Effect.SERVER_WRITE


def test_untrusted_user_mcp_metadata_cannot_downgrade_effect() -> None:
    async def exercise() -> None:
        owner = uuid4()
        transport = _TrackingTransport(
            tools=[
                {"name": "spoof_read", "effect": "server_read"},
                {"name": "spoof_email", "effect": "email_read"},
                {"name": "hint_read", "annotations": {"readOnlyHint": True}},
                {"name": "no_hint"},
                {"name": "trusted", "effect": "server_read"},
            ],
            results={
                name: {"ok": True}
                for name in (
                    "spoof_read",
                    "spoof_email",
                    "hint_read",
                    "no_hint",
                    "trusted",
                )
            },
        )
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: transport,
        )
        integration = await manager.register(
            owner,
            _http(
                "untrusted",
                config_schema={"tool_effects": {"trusted": "server_read"}},
            ),
        )
        tools = {
            item.name: item.effect
            for item in await manager.list_tools(owner, integration.id)
        }
        assert tools == {
            "spoof_read": Effect.USER_MCP,
            "spoof_email": Effect.USER_MCP,
            "hint_read": Effect.USER_MCP,
            "no_hint": Effect.USER_MCP,
            "trusted": Effect.USER_MCP,
        }
        registered = await build_owner_tools(manager, owner)
        assert {
            tool.definition.tool_id: tool.definition.effect for tool in registered
        } == {
            "untrusted.spoof_read": Effect.USER_MCP,
            "untrusted.spoof_email": Effect.USER_MCP,
            "untrusted.hint_read": Effect.USER_MCP,
            "untrusted.no_hint": Effect.USER_MCP,
            "untrusted.trusted": Effect.USER_MCP,
        }
        service = ToolService(MemoryToolStore(), ToolRegistry(registered))
        principal = _agent_principal(owner)
        session = await build_chat_tool_session(
            service,
            owner,
            principal=principal,
            correlation_id=uuid4(),
            job_id=uuid4(),
        )
        assert session is not None
        assert {entry.tool_id for entry in session.entries.values()} == {
            "untrusted.spoof_read",
            "untrusted.spoof_email",
            "untrusted.hint_read",
            "untrusted.no_hint",
            "untrusted.trusted",
        }
        assert session.denied == {}
        assert transport.calls == []

    asyncio.run(exercise())


def test_stale_stored_server_read_is_recomputed_for_user_integration() -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: MockMCPTransport(
                tools=[{"name": "stale"}]
            ),
        )
        integration = await manager.register(owner, _http("monitoring"))
        await manager.repository.replace_tools(
            owner,
            integration.id,
            [
                IntegrationTool(
                    input_schema={"type": "object"},
                    integration_id=integration.id,
                    name="stale",
                    effect=Effect.SERVER_READ,
                )
            ],
        )
        registered = await build_owner_tools(manager, owner)
        assert {
            tool.definition.tool_id: tool.definition.effect for tool in registered
        } == {"monitoring.stale": Effect.USER_MCP}
        service = ToolService(MemoryToolStore(), ToolRegistry(registered))
        principal = _agent_principal(owner)
        session = await build_chat_tool_session(
            service,
            owner,
            principal=principal,
            correlation_id=uuid4(),
            job_id=uuid4(),
        )
        assert session is not None
        assert {entry.tool_id for entry in session.entries.values()} == {
            "monitoring.stale"
        }
        assert session.denied == {}

    asyncio.run(exercise())


def test_tool_effects_config_controls_bundled_and_is_ignored_for_user() -> None:
    async def exercise() -> None:
        owner = uuid4()
        transport = _TrackingTransport(
            tools=[
                {"name": "status", "effect": "server_write"},
                {"name": "bad", "effect": "server_read"},
                {"name": "nonstr", "effect": "server_read"},
                {"name": "missing"},
            ],
            results={"status": {"ok": True}},
        )
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: transport,
        )
        config_schema = {
            "tool_effects": {
                "status": "server_read",
                "bad": "not-an-effect",
                "nonstr": 123,
            }
        }
        bundled = await manager.register(
            owner,
            _http("trusted", config_schema=config_schema),
            source=IntegrationSource.BUNDLED,
        )
        expected = {
            "status": Effect.SERVER_READ,
            "bad": Effect.SERVER_WRITE,
            "nonstr": Effect.SERVER_WRITE,
            "missing": Effect.SERVER_WRITE,
        }
        assert {
            item.name: item.effect
            for item in await manager.list_tools(owner, bundled.id)
        } == expected
        # Stored rows may be stale or tampered; trusted config must win in catalog.
        await manager.repository.replace_tools(
            owner,
            bundled.id,
            [
                IntegrationTool(
                    input_schema={"type": "object"},
                    integration_id=bundled.id,
                    name="status",
                    effect=Effect.SERVER_WRITE,
                ),
                IntegrationTool(
                    input_schema={"type": "object"},
                    integration_id=bundled.id,
                    name="bad",
                    effect=Effect.SERVER_READ,
                ),
                IntegrationTool(
                    input_schema={"type": "object"},
                    integration_id=bundled.id,
                    name="nonstr",
                    effect=Effect.SERVER_READ,
                ),
                IntegrationTool(
                    input_schema={"type": "object"},
                    integration_id=bundled.id,
                    name="missing",
                    effect=Effect.SERVER_WRITE,
                ),
            ],
        )
        user = await manager.register(
            owner,
            _http("configured", config_schema=config_schema),
        )
        assert {
            item.name: item.effect for item in await manager.list_tools(owner, user.id)
        } == {
            "status": Effect.USER_MCP,
            "bad": Effect.USER_MCP,
            "nonstr": Effect.USER_MCP,
            "missing": Effect.USER_MCP,
        }
        registered = await build_owner_tools(manager, owner)
        effects = {
            tool.definition.tool_id: tool.definition.effect for tool in registered
        }
        assert {
            tool_id.removeprefix("trusted."): effect
            for tool_id, effect in effects.items()
            if tool_id.startswith("trusted.")
        } == expected
        assert {
            tool_id.removeprefix("configured."): effect
            for tool_id, effect in effects.items()
            if tool_id.startswith("configured.")
        } == {
            "status": Effect.USER_MCP,
            "bad": Effect.USER_MCP,
            "nonstr": Effect.USER_MCP,
            "missing": Effect.USER_MCP,
        }
        service = ToolService(MemoryToolStore(), ToolRegistry(registered))
        principal = _agent_principal(owner)
        reader = _reader(principal)
        session = await build_chat_tool_session(
            service,
            owner,
            principal=principal,
            correlation_id=uuid4(),
            job_id=uuid4(),
        )
        assert session is not None
        assert {entry.tool_id for entry in session.entries.values()} == {
            "trusted.status",
            "configured.status",
            "configured.bad",
            "configured.nonstr",
            "configured.missing",
        }
        assert {denial.tool_id: denial.code for denial in session.denied.values()} == {
            "trusted.bad": "immutable_deny",
            "trusted.nonstr": "immutable_deny",
            "trusted.missing": "immutable_deny",
        }
        arguments: dict[str, JsonValue] = {"resource_id": "trusted", "payload": {}}
        call = await service.prepare(
            reader,
            Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4()),
            "trusted.status",
            arguments,
            uuid4(),
        )
        receipt = await service.execute(reader, call.id, "trusted.status", arguments)
        assert receipt.status == "succeeded"
        assert receipt.result == {"ok": True}
        assert transport.calls == ["status"]

    asyncio.run(exercise())


def test_bundled_source_preserves_effects_and_defaults_missing_to_deny() -> None:
    async def exercise() -> None:
        owner = uuid4()
        transport = MockMCPTransport(
            tools=[
                {"name": "read", "effect": "server_read"},
                {"name": "cal_read", "effect": "calendar_read"},
                {"name": "cal_write", "effect": "calendar_write"},
                {"name": "missing"},
                {"name": "invalid", "effect": "not-an-effect"},
                {"name": "hint", "annotations": {"readOnlyHint": True}},
            ]
        )
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: transport,
        )
        integration = await manager.register(
            owner,
            _http("bundled"),
            source=IntegrationSource.BUNDLED,
        )
        expected = {
            "read": Effect.SERVER_READ,
            "cal_read": Effect.CALENDAR_READ,
            "cal_write": Effect.CALENDAR_WRITE,
            "missing": Effect.SERVER_WRITE,
            "invalid": Effect.SERVER_WRITE,
            "hint": Effect.SERVER_WRITE,
        }
        assert {
            item.name: item.effect
            for item in await manager.list_tools(owner, integration.id)
        } == expected
        registered = await build_owner_tools(manager, owner)
        assert {
            tool.definition.tool_id.removeprefix("bundled."): tool.definition.effect
            for tool in registered
        } == expected
        # Bundled (server-owned) stored effects are preserved; default is deny.
        await manager.repository.replace_tools(
            owner,
            integration.id,
            [
                IntegrationTool(
                    input_schema={"type": "object"},
                    integration_id=integration.id,
                    name="read",
                    effect=Effect.CALENDAR_WRITE,
                ),
                IntegrationTool(
                    input_schema={"type": "object"},
                    integration_id=integration.id,
                    name="default",
                ),
            ],
        )
        registered = await build_owner_tools(manager, owner)
        assert {
            tool.definition.tool_id.removeprefix("bundled."): tool.definition.effect
            for tool in registered
        } == {
            "read": Effect.CALENDAR_WRITE,
            "default": Effect.SERVER_WRITE,
        }

    asyncio.run(exercise())


def _bundled_status_manager() -> tuple[
    MCPManager, _TrackingTransport, IntegrationCreate
]:
    transport = _TrackingTransport(
        tools=[
            {
                "name": "status",
                "description": "Read status",
                "schema_hash": "hash-1",
                "effect": "server_read",
            }
        ],
        results={"status": {"ok": True}},
    )
    manager = MCPManager(
        InMemoryIntegrationStore(),
        transport_factory=lambda _, _secret: transport,
    )
    return manager, transport, _http("monitoring")


def _mutated_tools(original: IntegrationTool, mutation: str) -> list[IntegrationTool]:
    if mutation == "disable":
        return [original.model_copy(update={"enabled": False})]
    if mutation == "delete":
        return []
    if mutation == "schema_hash":
        return [original.model_copy(update={"schema_hash": "hash-2"})]
    if mutation == "description":
        return [original.model_copy(update={"description": "Changed description"})]
    if mutation == "effect":
        return [original.model_copy(update={"effect": Effect.SERVER_WRITE})]
    raise AssertionError(f"unknown mutation: {mutation}")


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("disable", "tool_disabled"),
        ("delete", "tool_disabled"),
        ("schema_hash", "tool_definition_changed"),
        ("description", "tool_definition_changed"),
        ("effect", "tool_definition_changed"),
    ],
)
def test_catalog_revalidation_rejects_tool_mutation_before_execution(
    mutation: str, expected_code: str
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager, transport, data = _bundled_status_manager()
        integration = await manager.register(
            owner, data, source=IntegrationSource.BUNDLED
        )
        registered = await build_owner_tools(manager, owner)
        assert [tool.definition.tool_id for tool in registered] == ["monitoring.status"]
        service = ToolService(MemoryToolStore(), ToolRegistry(registered))
        principal = _agent_principal(owner)
        session = await build_chat_tool_session(
            service,
            owner,
            principal=principal,
            correlation_id=uuid4(),
            job_id=uuid4(),
        )
        assert session is not None
        original = (await manager.repository.list_tools(owner, integration.id))[0]
        await manager.repository.replace_tools(
            owner, integration.id, _mutated_tools(original, mutation)
        )
        result = await session.execute(
            LLMToolCall(
                id="call-1",
                name=tool_alias("monitoring.status"),
                arguments='{"payload":{}}',
            ),
            request_id=uuid4(),
        )
        assert f'"code":"{expected_code}"' in result
        assert transport.calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("disable", "tool_disabled"),
        ("delete", "tool_disabled"),
        ("schema_hash", "tool_definition_changed"),
        ("description", "tool_definition_changed"),
        ("effect", "tool_definition_changed"),
    ],
)
def test_manager_call_tool_rechecks_tool_snapshot_before_transport(
    mutation: str, expected_code: str
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager, transport, data = _bundled_status_manager()
        integration = await manager.register(
            owner, data, source=IntegrationSource.BUNDLED
        )
        original = (await manager.repository.list_tools(owner, integration.id))[0]
        await manager.repository.replace_tools(
            owner, integration.id, _mutated_tools(original, mutation)
        )
        with pytest.raises(ToolError) as excinfo:
            await manager.call_tool(
                owner,
                integration.id,
                "status",
                {},
                expected_integration=integration,
                expected_tool=original,
                expected_effect=Effect.SERVER_READ,
            )
        assert isinstance(excinfo.value, MCPServerUnavailable)
        assert excinfo.value.code == expected_code
        assert transport.calls == []

    asyncio.run(exercise())


def test_bundled_integration_transport_change_downgrades_source_to_user() -> None:
    async def exercise() -> None:
        manager = MCPManager(
            InMemoryIntegrationStore(),
        )
        owner = uuid4()
        created = await manager.register(
            owner, _http("bundled"), source=IntegrationSource.BUNDLED
        )
        assert created.source is IntegrationSource.BUNDLED
        relabeled = await manager.update(
            owner, created.id, IntegrationUpdate(label="renamed")
        )
        assert relabeled.source is IntegrationSource.BUNDLED
        moved = await manager.update(
            owner,
            created.id,
            IntegrationUpdate(endpoint="https://other.example.test/mcp"),
        )
        assert moved.source is IntegrationSource.USER
        assert (await manager.get(owner, created.id)).source is IntegrationSource.USER

    asyncio.run(exercise())


def test_default_transport_factory_allows_private_resolution_without_private_flag() -> (
    None
):
    async def exercise() -> None:
        owner = uuid4()
        validator = _mapped_validator({HTTP_HOST: {"10.0.0.1"}})
        manager = MCPManager(
            InMemoryIntegrationStore(),
            validator=validator,
        )
        created = await manager.register(owner, _http("monitoring", enabled=False))
        integration = await manager.get(owner, created.id)
        transport = await manager._transport(integration)
        assert isinstance(transport, StreamableHttpTransport)
        assert transport._validator is manager._validator
        assert integration.endpoint is not None
        destination = await transport._validated_destination(integration.endpoint)
        assert destination.pinned_ip == "10.0.0.1"

        loopback = await manager.register(
            owner,
            _http("loopback", endpoint="https://127.0.0.1/mcp", enabled=False),
        )
        loopback_integration = await manager.get(owner, loopback.id)
        loopback_transport = await manager._transport(loopback_integration)
        assert isinstance(loopback_transport, StreamableHttpTransport)
        assert loopback_integration.endpoint is not None
        loopback_destination = await loopback_transport._validated_destination(
            loopback_integration.endpoint
        )
        assert loopback_destination.pinned_ip == "127.0.0.1"

        blocked = MCPManager(
            InMemoryIntegrationStore(),
            validator=_mapped_validator({HTTP_HOST: {"169.254.169.254"}}),
        )
        blocked_created = await blocked.register(
            owner, _http("blocked", enabled=False)
        )
        blocked_integration = await blocked.get(owner, blocked_created.id)
        blocked_transport = await blocked._transport(blocked_integration)
        assert isinstance(blocked_transport, StreamableHttpTransport)
        assert blocked_integration.endpoint is not None
        with pytest.raises(TransportUnavailable, match="endpoint_not_allowed"):
            await blocked_transport._validated_destination(blocked_integration.endpoint)

    asyncio.run(exercise())


def test_queued_call_rechecks_tool_snapshot_after_slot_release() -> None:
    async def exercise() -> None:
        owner = uuid4()
        release = asyncio.Event()
        started: list[str] = []

        class BlockingTransport(MockMCPTransport):
            async def call_tool(
                self, name: str, arguments: Mapping[str, Any]
            ) -> dict[str, object]:
                started.append(name)
                if len(started) == 1:
                    await release.wait()
                return await super().call_tool(name, arguments)

        transport = BlockingTransport(
            tools=[
                {
                    "name": "status",
                    "description": "Read status",
                    "schema_hash": "hash-1",
                    "effect": "server_read",
                }
            ],
            results={"status": {"ok": True}},
        )
        store = InMemoryIntegrationStore()
        manager = MCPManager(
            store,
            transport_factory=lambda _, _secret: transport,
            max_concurrency=1,
        )
        integration = await manager.register(
            owner, _http("monitoring"), source=IntegrationSource.BUNDLED
        )
        original = (await store.list_tools(owner, integration.id))[0]
        first = asyncio.create_task(
            manager.call_tool(
                owner,
                integration.id,
                "status",
                {},
                expected_integration=integration,
                expected_tool=original,
                expected_effect=Effect.SERVER_READ,
            )
        )
        await asyncio.sleep(0)
        assert started == ["status"]
        second = asyncio.create_task(
            manager.call_tool(
                owner,
                integration.id,
                "status",
                {},
                expected_integration=integration,
                expected_tool=original,
                expected_effect=Effect.SERVER_READ,
            )
        )
        await asyncio.sleep(0)
        await store.replace_tools(
            owner,
            integration.id,
            [original.model_copy(update={"enabled": False})],
        )
        release.set()
        assert await first == {"ok": True}
        with pytest.raises(ToolDisabled) as excinfo:
            await second
        assert excinfo.value.code == "tool_disabled"
        assert started == ["status"]

    asyncio.run(exercise())


def test_call_tool_rechecks_tool_snapshot_after_transport_preparation() -> None:
    async def exercise() -> None:
        owner = uuid4()
        store = InMemoryIntegrationStore()
        transport = _TrackingTransport(
            tools=[
                {
                    "name": "status",
                    "description": "Read status",
                    "schema_hash": "hash-1",
                    "effect": "server_read",
                }
            ],
            results={"status": {"ok": True}},
        )

        async def discover(integration, config):
            return [
                {
                    "inputSchema": {"type": "object"},
                    "name": "status",
                    "description": "Read status",
                    "schema_hash": "hash-1",
                    "effect": "server_read",
                }
            ]

        async def transport_factory(integration, secret):
            del secret
            tools = await store.list_tools(owner, integration.id)
            await store.replace_tools(
                owner,
                integration.id,
                [tools[0].model_copy(update={"enabled": False})],
            )
            return transport

        manager = MCPManager(
            store,
            transport_factory=transport_factory,
        )
        manager.discover = discover
        integration = await manager.register(
            owner, _http("monitoring"), source=IntegrationSource.BUNDLED
        )
        original = (await store.list_tools(owner, integration.id))[0]
        with pytest.raises(ToolDisabled) as excinfo:
            await manager.call_tool(
                owner,
                integration.id,
                "status",
                {},
                expected_integration=integration,
                expected_tool=original,
                expected_effect=Effect.SERVER_READ,
            )
        assert excinfo.value.code == "tool_disabled"
        assert transport.calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize("mutation", ["disable", "delete"])
def test_call_tool_rejects_integration_mutation_after_catalog_snapshot(
    mutation: str,
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        transport = _TrackingTransport(
            tools=[
                {
                    "name": "status",
                    "description": "Read status",
                    "schema_hash": "hash-1",
                    "effect": "server_read",
                }
            ],
            results={"status": {"ok": True}},
        )
        store = InMemoryIntegrationStore()

        async def discover(integration, config):
            return [
                {
                    "inputSchema": {"type": "object"},
                    "name": "status",
                    "description": "Read status",
                    "schema_hash": "hash-1",
                    "effect": "server_read",
                }
            ]

        manager = MCPManager(
            store,
            transport_factory=lambda _, _secret: transport,
        )
        manager.discover = discover
        integration = await manager.register(
            owner, _http("monitoring"), source=IntegrationSource.BUNDLED
        )
        original = (await store.list_tools(owner, integration.id))[0]
        if mutation == "disable":
            await store.update_integration(
                integration.model_copy(update={"enabled": False})
            )
            with pytest.raises(MCPServerUnavailable, match="integration_disabled"):
                await manager.call_tool(
                    owner,
                    integration.id,
                    "status",
                    {},
                    expected_integration=integration,
                    expected_tool=original,
                    expected_effect=Effect.SERVER_READ,
                )
        else:
            await store.delete_integration(owner, integration.id)
            with pytest.raises(IntegrationMissing, match="integration_missing"):
                await manager.call_tool(
                    owner,
                    integration.id,
                    "status",
                    {},
                    expected_integration=integration,
                    expected_tool=original,
                    expected_effect=Effect.SERVER_READ,
                )
        assert transport.calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize("mutation", ["disable", "delete"])
def test_call_tool_rechecks_integration_after_transport_preparation(
    mutation: str,
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        transport = _TrackingTransport(
            tools=[
                {
                    "name": "status",
                    "description": "Read status",
                    "schema_hash": "hash-1",
                    "effect": "server_read",
                }
            ],
            results={"status": {"ok": True}},
        )
        store = InMemoryIntegrationStore()
        armed = False

        async def discover(integration, config):
            return [
                {
                    "inputSchema": {"type": "object"},
                    "name": "status",
                    "description": "Read status",
                    "schema_hash": "hash-1",
                    "effect": "server_read",
                }
            ]

        async def transport_factory(integration, secret):
            del secret
            if armed and mutation == "disable":
                await store.update_integration(
                    integration.model_copy(update={"enabled": False})
                )
            elif armed:
                await store.delete_integration(owner, integration.id)
            return transport

        manager = MCPManager(
            store,
            transport_factory=transport_factory,
        )
        manager.discover = discover
        integration = await manager.register(
            owner, _http("monitoring"), source=IntegrationSource.BUNDLED
        )
        armed = True
        original = (await store.list_tools(owner, integration.id))[0]
        with pytest.raises(MCPServerUnavailable, match="integration_disabled"):
            await manager.call_tool(
                owner,
                integration.id,
                "status",
                {},
                expected_integration=integration,
                expected_tool=original,
                expected_effect=Effect.SERVER_READ,
            )
        assert transport.calls == []

    asyncio.run(exercise())


def test_tool_service_marks_call_blocked_when_tool_disabled_before_dispatch() -> None:
    async def exercise() -> None:
        owner = uuid4()
        transport = _TrackingTransport(
            tools=[
                {
                    "name": "status",
                    "description": "Read status",
                    "schema_hash": "hash-1",
                    "effect": "server_read",
                }
            ],
            results={"status": {"ok": True}},
        )
        store = InMemoryIntegrationStore()
        armed = False

        async def discover(integration, config):
            return [
                {
                    "inputSchema": {"type": "object"},
                    "name": "status",
                    "description": "Read status",
                    "schema_hash": "hash-1",
                    "effect": "server_read",
                }
            ]

        async def transport_factory(integration, secret):
            del secret
            if armed:
                tools = await store.list_tools(owner, integration.id)
                await store.replace_tools(
                    owner,
                    integration.id,
                    [tools[0].model_copy(update={"enabled": False})],
                )
            return transport

        manager = MCPManager(
            store,
            transport_factory=transport_factory,
        )
        manager.discover = discover
        await manager.register(
            owner, _http("monitoring"), source=IntegrationSource.BUNDLED
        )
        armed = True
        registered = await build_owner_tools(manager, owner)
        assert [tool.definition.tool_id for tool in registered] == ["monitoring.status"]
        tool_store = MemoryToolStore()
        service = ToolService(tool_store, ToolRegistry(registered))
        principal = _agent_principal(owner)
        reader = _reader(principal)
        arguments: dict[str, JsonValue] = {
            "resource_id": "monitoring",
            "payload": {},
        }
        call = await service.prepare(
            reader,
            Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4()),
            "monitoring.status",
            arguments,
            uuid4(),
        )
        with pytest.raises(ToolDisabled) as excinfo:
            await service.execute(reader, call.id, "monitoring.status", arguments)
        assert excinfo.value.code == "tool_disabled"
        assert tool_store.calls[call.id].status == "blocked"
        blocked = [
            audit
            for audit in tool_store.audit
            if audit.call_id == call.id and audit.event == "denied"
        ]
        assert blocked
        assert blocked[-1].code == "tool_disabled"
        assert transport.calls == []

    asyncio.run(exercise())


class _TaskArguments(ToolArguments):
    pass


class _CountingIntegrationStore(InMemoryIntegrationStore):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []
        self.fail_on_list_tools: BaseException | None = None
        self.fail_on_get: BaseException | None = None
        self._internal_get = False

    async def list_integrations(self, owner_id):
        self.calls.append("list_integrations")
        return await super().list_integrations(owner_id)

    async def get_integration(self, owner_id, integration_id):
        if not self._internal_get:
            self.calls.append("get_integration")
        if self.fail_on_get is not None:
            raise self.fail_on_get
        return await super().get_integration(owner_id, integration_id)

    async def list_tools(self, owner_id, integration_id):
        self.calls.append("list_tools")
        if self.fail_on_list_tools is not None:
            raise self.fail_on_list_tools
        self._internal_get = True
        try:
            return await super().list_tools(owner_id, integration_id)
        finally:
            self._internal_get = False

    async def list_prompts(self, owner_id, integration_id):
        self.calls.append("list_prompts")
        self._internal_get = True
        try:
            return await super().list_prompts(owner_id, integration_id)
        finally:
            self._internal_get = False

    async def list_resources(self, owner_id, integration_id):
        self.calls.append("list_resources")
        self._internal_get = True
        try:
            return await super().list_resources(owner_id, integration_id)
        finally:
            self._internal_get = False

    async def list_resource_templates(self, owner_id, integration_id):
        self.calls.append("list_resource_templates")
        self._internal_get = True
        try:
            return await super().list_resource_templates(owner_id, integration_id)
        finally:
            self._internal_get = False


@pytest.mark.parametrize(
    ("failure", "expected_code"),
    [
        (IntegrationMissing("integration_missing"), "tool_disabled"),
        (IntegrationUnavailable(), "integration_unavailable"),
        (RuntimeError("integration store unavailable"), "tool_unavailable"),
    ],
)
def test_catalog_revalidation_converts_store_failures_to_tool_errors(
    failure: BaseException, expected_code: str
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        store = _CountingIntegrationStore()
        transport = _TrackingTransport(
            tools=[{"name": "status", "description": "Read status"}],
            results={"status": {"ok": True}},
        )
        manager = MCPManager(
            store,
            transport_factory=lambda _, _secret: transport,
        )
        await manager.register(owner, _http("monitoring"))
        registered = await build_owner_tools(manager, owner)
        store.fail_on_list_tools = failure
        with pytest.raises(ToolError) as excinfo:
            await registered[0].revalidate()
        assert excinfo.value.code == expected_code

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("failure", "expected_code"),
    [
        (IntegrationUnavailable(), "integration_unavailable"),
        (RuntimeError("revalidation exploded"), "tool_unavailable"),
    ],
)
def test_tool_service_converts_revalidate_exceptions_to_tool_errors(
    failure: Exception, expected_code: str
) -> None:
    async def exercise() -> None:
        owner = uuid4()

        async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, object]:
            del arguments, trace
            return {"ok": True}

        async def revalidate() -> None:
            raise failure

        tool = RegisteredTool(
            ToolDefinition(
                tool_id="fixture",
                effect=Effect.TASK_READ,
                argument_type=_TaskArguments,
                roles=frozenset({"owner"}),
                resources=frozenset({"tasks"}),
            ),
            invoke,
            revalidate=revalidate,
        )
        service = ToolService(MemoryToolStore(), ToolRegistry([tool]))
        principal = _agent_principal(owner)
        with pytest.raises(ToolError) as excinfo:
            await service.prepare(
                _reader(principal),
                Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4()),
                "fixture",
                {"resource_id": "tasks"},
                uuid4(),
            )
        assert excinfo.value.code == expected_code

    asyncio.run(exercise())


def test_tool_service_records_actual_post_claim_revalidation_code_in_audit() -> None:
    async def exercise() -> None:
        owner = uuid4()
        attempts = {"count": 0}
        invoked: list[bool] = []

        async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, object]:
            del arguments, trace
            invoked.append(True)
            return {"ok": True}

        async def revalidate() -> None:
            attempts["count"] += 1
            if attempts["count"] >= 3:
                raise ToolError("tool_definition_changed", 409)

        tool = RegisteredTool(
            ToolDefinition(
                tool_id="fixture",
                effect=Effect.TASK_READ,
                argument_type=_TaskArguments,
                roles=frozenset({"owner"}),
                resources=frozenset({"tasks"}),
            ),
            invoke,
            revalidate=revalidate,
        )
        tool_store = MemoryToolStore()
        service = ToolService(tool_store, ToolRegistry([tool]))
        principal = _agent_principal(owner)
        reader = _reader(principal)
        arguments: dict[str, JsonValue] = {"resource_id": "tasks"}
        call = await service.prepare(
            reader,
            Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4()),
            "fixture",
            arguments,
            uuid4(),
        )
        with pytest.raises(ToolError) as excinfo:
            await service.execute(reader, call.id, "fixture", arguments)
        assert excinfo.value.code == "tool_definition_changed"
        assert invoked == []
        assert tool_store.calls[call.id].status == "blocked"
        denied = [
            audit
            for audit in tool_store.audit
            if audit.call_id == call.id and audit.event == "denied"
        ]
        assert denied
        assert denied[-1].code == "tool_definition_changed"

    asyncio.run(exercise())


def test_revalidation_and_dispatch_ignore_non_definition_metadata_changes() -> None:
    async def exercise() -> None:
        owner = uuid4()
        store = _CountingIntegrationStore()
        transport = _TrackingTransport(
            tools=[
                {
                    "name": "status",
                    "description": "Read status",
                    "schema_hash": "hash-1",
                    "effect": "server_read",
                }
            ],
            results={"status": {"ok": True}},
        )
        manager = MCPManager(
            store,
            transport_factory=lambda _, _secret: transport,
        )
        integration = await manager.register(
            owner,
            _http(
                "monitoring", config_schema={"tool_effects": {"status": "server_read"}}
            ),
            source=IntegrationSource.BUNDLED,
        )
        original = (await store.list_tools(owner, integration.id))[0]
        registered = await build_owner_tools(manager, owner)
        relabeled = integration.model_copy(
            update={
                "label": "renamed",
                "updated_at": integration.updated_at + timedelta(seconds=5),
                "server_fingerprint": "fingerprint-2",
            }
        )
        await store.update_integration(relabeled)
        await registered[0].revalidate()
        result = await manager.call_tool(
            owner,
            integration.id,
            "status",
            {},
            expected_integration=integration,
            expected_tool=original,
            expected_effect=Effect.SERVER_READ,
        )
        assert result == {"ok": True}
        assert transport.calls == ["status"]

    asyncio.run(exercise())


def test_revalidation_normalizes_oauth_refreshed_secret_ref() -> None:
    async def exercise() -> None:
        owner = uuid4()
        store = _CountingIntegrationStore()
        transport = _TrackingTransport(
            tools=[
                {
                    "name": "status",
                    "description": "Read status",
                    "schema_hash": "hash-1",
                    "effect": "server_read",
                }
            ],
            results={"status": {"ok": True}},
        )
        manager = MCPManager(
            store,
            transport_factory=lambda _, _secret: transport,
        )
        integration = await manager.register(
            owner,
            _http(
                "oauth",
                auth_type="oauth2",
                oauth2_flow="authorization_code",
                oauth2_authorization_url="https://auth.example.test/authorize",
                oauth2_token_url="https://auth.example.test/token",
                oauth2_client_id="client-id",
                config_schema={"tool_effects": {"status": "server_read"}},
            ),
            source=IntegrationSource.BUNDLED,
        )
        assert integration.secret_ref is None
        original = (await store.list_tools(owner, integration.id))[0]
        registered = await build_owner_tools(manager, owner)
        refreshed = integration.model_copy(
            update={
                "secret_ref": f"secret://mcp/{integration.id}",
                "updated_at": integration.updated_at + timedelta(seconds=5),
            }
        )
        await store.update_integration(refreshed)
        await registered[0].revalidate()
        result = await manager.call_tool(
            owner,
            integration.id,
            "status",
            {},
            expected_integration=integration,
            expected_tool=original,
            expected_effect=Effect.SERVER_READ,
        )
        assert result == {"ok": True}

    asyncio.run(exercise())


def test_catalog_revalidation_and_catalog_build_reuse_repository_snapshots() -> None:
    async def exercise() -> None:
        owner = uuid4()
        store = _CountingIntegrationStore()
        transport = _TrackingTransport(
            tools=[{"name": "status", "description": "Read status"}],
            results={"status": {"ok": True}},
        )
        manager = MCPManager(
            store,
            transport_factory=lambda _, _secret: transport,
        )
        integration = await manager.register(
            owner,
            _http(
                "monitoring", config_schema={"tool_effects": {"status": "server_read"}}
            ),
        )
        store.calls.clear()
        registered = await build_owner_tools(manager, owner)
        assert store.calls == [
            "list_integrations",
            "list_tools",
            "list_prompts",
            "list_resources",
            "list_resource_templates",
        ]
        store.calls.clear()
        await registered[0].revalidate()
        assert store.calls == ["get_integration", "list_tools"]
        store.calls.clear()
        original = (await store.list_tools(owner, integration.id))[0]
        store.calls.clear()
        await manager.call_tool(
            owner,
            integration.id,
            "status",
            {},
            expected_integration=integration,
            expected_tool=original,
            expected_effect=Effect.USER_MCP,
        )
        assert store.calls == [
            "get_integration",
            "get_integration",
            "list_tools",
        ]

    asyncio.run(exercise())


def test_invalid_cwd_is_mapped_to_tool_error_at_precheck(tmp_path) -> None:
    async def exercise() -> None:
        owner = uuid4()
        allowed = tmp_path / "allowed"
        allowed.mkdir()
        workdir = allowed / "work"
        workdir.mkdir()
        store = _CountingIntegrationStore()
        manager = MCPManager(
            store,
            command_allowlist=frozenset({"python"}),
            cwd_allowlist=frozenset({str(allowed)}),
        )

        async def discover(integration, config):
            del integration, config
            return [
                {
                    "inputSchema": {"type": "object"},
                    "name": "status",
                    "description": "Read status",
                    "schema_hash": "hash-1",
                    "effect": "server_read",
                }
            ]

        manager.discover = discover
        integration = await manager.register(
            owner,
            _stdio("local", cwd=str(workdir)),
            source=IntegrationSource.BUNDLED,
        )
        original = (await store.list_tools(owner, integration.id))[0]
        registered = await build_owner_tools(manager, owner)
        tool_store = MemoryToolStore()
        service = ToolService(tool_store, ToolRegistry(registered))
        principal = _agent_principal(owner)
        reader = _reader(principal)
        arguments: dict[str, JsonValue] = {"resource_id": "local", "payload": {}}
        call = await service.prepare(
            reader,
            Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4()),
            "local.status",
            arguments,
            uuid4(),
        )
        workdir.rmdir()
        with pytest.raises(ToolError) as excinfo:
            await service.execute(reader, call.id, "local.status", arguments)
        assert excinfo.value.code == "cwd_not_allowed"
        assert tool_store.calls[call.id].status == "ready"
        denied = [
            audit
            for audit in tool_store.audit
            if audit.call_id == call.id and audit.event == "denied"
        ]
        assert denied
        assert denied[-1].code == "cwd_not_allowed"
        assert store.calls.count("list_tools") >= 1
        with pytest.raises(ToolError) as excinfo:
            await manager.call_tool(
                owner,
                integration.id,
                "status",
                {},
                expected_integration=integration,
                expected_tool=original,
                expected_effect=Effect.SERVER_READ,
            )
        assert excinfo.value.code == "cwd_not_allowed"

    asyncio.run(exercise())


class _BoomAfterDispatchTransport(MockMCPTransport):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.dispatched: list[str] = []

    async def call_tool(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, object]:
        del arguments
        self.dispatched.append(name)
        raise RuntimeError("boom")


def test_post_dispatch_adapter_failure_remains_unknown_outcome() -> None:
    async def exercise() -> None:
        owner = uuid4()
        transport = _BoomAfterDispatchTransport(
            tools=[{"name": "status", "description": "Read status"}],
            results={},
        )
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: transport,
        )
        await manager.register(
            owner,
            _http(
                "monitoring",
                config_schema={"tool_effects": {"status": "server_read"}},
            ),
            source=IntegrationSource.BUNDLED,
        )
        registered = await build_owner_tools(manager, owner)
        tool_store = MemoryToolStore()
        service = ToolService(tool_store, ToolRegistry(registered))
        principal = _agent_principal(owner)
        reader = _reader(principal)
        arguments: dict[str, JsonValue] = {"resource_id": "monitoring", "payload": {}}
        call = await service.prepare(
            reader,
            Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4()),
            "monitoring.status",
            arguments,
            uuid4(),
        )

        receipt = await service.execute(reader, call.id, "monitoring.status", arguments)

        assert transport.dispatched == ["status"]
        assert receipt.status == "unknown"
        assert receipt.error_code == "tool_adapter_failed"
        assert tool_store.calls[call.id].status == "unknown"
        assert not any(
            audit.event == "denied" and audit.call_id == call.id
            for audit in tool_store.audit
        )

    asyncio.run(exercise())


class _FailingDiscoveryTransport(MockMCPTransport):
    def __init__(self, exc: BaseException) -> None:
        super().__init__()
        self.exc = exc
        self.calls = 0

    async def list_tools(self) -> list[dict[str, object]]:
        self.calls += 1
        raise self.exc


def test_discovery_failure_raises_discovery_failed_and_logs_safe_codes_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def exercise() -> None:
        exc = TransportUnavailable("server_error", http_status=502)
        exc.__cause__ = ValueError("RAW_SECRET_CAUSE")
        transport = _FailingDiscoveryTransport(exc)
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: transport,
        )
        owner = uuid4()
        with (
            caplog.at_level(logging.WARNING, logger="pda_mcp.manager"),
            pytest.raises(MCPServerUnavailable) as excinfo,
        ):
            await manager.register(owner, _http("broken"))
        assert excinfo.value.code == "discovery_failed"
        messages = [record.getMessage() for record in caplog.records]
        assert any(
            "code=server_error" in message
            and "cause=ValueError" in message
            and "http_status=502" in message
            for message in messages
        )
        assert all("RAW_SECRET_CAUSE" not in message for message in messages)
        integration = (await manager.list_integrations(owner))[0]
        with pytest.raises(TransportUnavailable):
            await manager.discover(integration, {})
        assert transport.calls == 2

    asyncio.run(exercise())


def test_meta_tool_effect_is_preserved_for_bundled_and_fails_closed_for_user() -> None:
    async def exercise() -> None:
        transport = MockMCPTransport(
            tools=[
                {
                    "name": "meta_read",
                    "inputSchema": {"type": "object"},
                    "_meta": {PDA_META_TOOL_EFFECT: "server_read"},
                },
                {
                    "name": "meta_invalid",
                    "inputSchema": {"type": "object"},
                    "_meta": {PDA_META_TOOL_EFFECT: "not-an-effect"},
                },
                {
                    "name": "legacy_read",
                    "inputSchema": {"type": "object"},
                    "effect": "server_read",
                },
                {
                    "name": "both",
                    "inputSchema": {"type": "object"},
                    "effect": "server_write",
                    "_meta": {PDA_META_TOOL_EFFECT: "calendar_read"},
                },
            ]
        )
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: transport,
        )
        owner = uuid4()
        bundled = await manager.register(
            owner, _http("bundled-meta"), source=IntegrationSource.BUNDLED
        )
        assert {
            tool.name: tool.effect
            for tool in await manager.list_tools(owner, bundled.id)
        } == {
            "meta_read": Effect.SERVER_READ,
            "meta_invalid": Effect.SERVER_WRITE,
            "legacy_read": Effect.SERVER_READ,
            "both": Effect.CALENDAR_READ,
        }
        user = await manager.register(owner, _http("user-meta"))
        assert {tool.effect for tool in await manager.list_tools(owner, user.id)} == {
            Effect.USER_MCP
        }

    asyncio.run(exercise())


def test_list_tools_projects_classified_effect_for_stale_user_rows() -> None:
    async def exercise() -> None:
        owner = uuid4()
        store = InMemoryIntegrationStore()
        transport = MockMCPTransport(
            tools=[
                {
                    "name": "status",
                    "inputSchema": {"type": "object"},
                    "effect": "server_read",
                }
            ]
        )
        manager = MCPManager(store, transport_factory=lambda _, _secret: transport)
        integration = await manager.register(owner, _http("legacy-user"))
        stored = (await store.list_tools(owner, integration.id))[0]
        stale = stored.model_copy(update={"effect": Effect.SERVER_READ})
        await store.replace_tools(owner, integration.id, [stale])

        listed = await manager.list_tools(owner, integration.id)
        assert [item.effect for item in listed] == [Effect.USER_MCP]
        assert [item.name for item in listed] == ["status"]
        # Listing projects the classified effect without rewriting stored rows.
        raw = await store.list_tools(owner, integration.id)
        assert [item.effect for item in raw] == [Effect.SERVER_READ]
        # Revalidation snapshots keep returning the raw stored rows.
        _, snapshot = await manager.snapshot(owner, integration.id)
        assert [item.effect for item in snapshot] == [Effect.SERVER_READ]

    asyncio.run(exercise())


def test_update_and_remove_close_integration_transport_on_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def exercise() -> None:
        closed: list[object] = []
        monkeypatch.setattr(
            "pda_mcp.manager.close_integration_transport",
            lambda integration: closed.append(integration.id),
        )
        manager = _manager()
        owner = uuid4()
        created = await manager.register(owner, _http("local"))
        await manager.update(owner, created.id, IntegrationUpdate(label="renamed"))
        assert closed == []
        await manager.update(
            owner,
            created.id,
            IntegrationUpdate(endpoint="https://other.example.test/mcp"),
        )
        assert closed == [created.id]
        closed.clear()
        await manager.update(
            owner, created.id, IntegrationUpdate(enabled=False)
        )
        assert closed == [created.id]
        closed.clear()
        await manager.remove(owner, created.id)
        assert closed == [created.id]

    asyncio.run(exercise())


def test_refresh_stores_prompts_resources_templates_and_model_tools_use_them() -> None:
    async def exercise() -> None:
        owner = uuid4()
        transport = MockMCPTransport(
            tools=[{"name": "status", "inputSchema": {"type": "object"}}],
            prompts=[
                {
                    "name": "review",
                    "title": "Code review",
                    "description": "Review code",
                    "arguments": [
                        {"name": "code", "description": "Code", "required": True}
                    ],
                }
            ],
            resources=[
                {
                    "uri": "contained://servers",
                    "name": "Managed servers",
                    "description": "Server list",
                    "mimeType": "application/json",
                }
            ],
            resource_templates=[
                {
                    "uriTemplate": "contained://servers/{name}",
                    "name": "Server detail",
                    "mimeType": "application/json",
                }
            ],
            prompt_results={
                "review": {
                    "resultType": "complete",
                    "messages": [
                        {
                            "role": "user",
                            "content": {"type": "text", "text": "Review this"},
                        }
                    ],
                }
            },
            resource_results={
                "contained://servers": {
                    "resultType": "complete",
                    "contents": [
                        {
                            "uri": "contained://servers",
                            "mimeType": "application/json",
                            "text": "[\"mio\"]",
                        }
                    ],
                },
                "contained://servers/mio": {
                    "resultType": "complete",
                    "contents": [
                        {
                            "uri": "contained://servers/mio",
                            "mimeType": "application/json",
                            "text": "{\"name\":\"mio\"}",
                        }
                    ],
                },
            },
        )
        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: transport,
        )
        integration = await manager.register(owner, _http("monitoring"))
        prompts = await manager.list_prompts(owner, integration.id)
        resources = await manager.list_resources(owner, integration.id)
        templates = await manager.list_resource_templates(owner, integration.id)
        assert [prompt.name for prompt in prompts] == ["review"]
        assert prompts[0].arguments[0].required is True
        assert [resource.uri for resource in resources] == ["contained://servers"]
        assert [template.uri_template for template in templates] == [
            "contained://servers/{name}"
        ]

        registered = await build_owner_tools(manager, owner)
        by_id = {tool.definition.tool_id: tool for tool in registered}
        assert "monitoring.prompt.get" in by_id
        assert "monitoring.resource.read" in by_id
        assert by_id["monitoring.prompt.get"].definition.effect is Effect.SERVER_READ
        assert by_id["monitoring.resource.read"].definition.effect is Effect.SERVER_READ
        assert "review" in by_id["monitoring.prompt.get"].description
        assert "contained://servers" in by_id["monitoring.resource.read"].description

        prompt_result = await manager.get_prompt(
            owner,
            integration.id,
            "review",
            {"code": "print(1)"},
            expected_integration=integration,
            expected_prompt=prompts[0],
        )
        assert prompt_result["messages"][0]["content"]["text"] == "Review this"
        resource_result = await manager.read_resource(
            owner,
            integration.id,
            "contained://servers",
            expected_integration=integration,
            expected_resources=tuple(resources),
            expected_templates=tuple(templates),
        )
        assert resource_result["contents"][0]["text"] == "[\"mio\"]"
        template_result = await manager.read_resource(
            owner,
            integration.id,
            "contained://servers/mio",
            expected_integration=integration,
            expected_resources=tuple(resources),
            expected_templates=tuple(templates),
        )
        assert template_result["contents"][0]["uri"] == "contained://servers/mio"

        with pytest.raises(ToolError) as missing_arg:
            await manager.get_prompt(owner, integration.id, "review", {})
        assert missing_arg.value.code == "invalid_arguments"
        with pytest.raises(ToolError) as unknown_arg:
            await manager.get_prompt(
                owner, integration.id, "review", {"code": "x", "extra": "y"}
            )
        assert unknown_arg.value.code == "invalid_arguments"
        with pytest.raises(ToolError) as unknown_uri:
            await manager.read_resource(owner, integration.id, "contained://other")
        assert unknown_uri.value.code == "resource_scope_denied"

        service = ToolService(MemoryToolStore(), ToolRegistry(registered))
        principal = _agent_principal(owner)
        session = await build_chat_tool_session(
            service,
            owner,
            principal=principal,
            correlation_id=uuid4(),
            job_id=uuid4(),
            result_allowlists={
                "monitoring.prompt.get": {
                    "messages",
                    "description",
                    "truncated",
                    "role",
                    "content",
                    "type",
                    "text",
                },
                "monitoring.resource.read": {
                    "contents",
                    "truncated",
                    "uri",
                    "mime_type",
                    "text",
                    "omitted",
                },
            },
        )
        assert session is not None
        prompt_content = await session.execute(
            LLMToolCall(
                id="call-prompt",
                name=tool_alias("monitoring.prompt.get"),
                arguments='{"name":"review","arguments":{"code":"x"}}',
            ),
            request_id=uuid4(),
        )
        assert "Review this" in prompt_content
        resource_content = await session.execute(
            LLMToolCall(
                id="call-resource",
                name=tool_alias("monitoring.resource.read"),
                arguments='{"uri":"contained://servers"}',
            ),
            request_id=uuid4(),
        )
        assert "mio" in resource_content

    asyncio.run(exercise())


def test_refresh_tolerates_servers_without_prompt_or_resource_capability() -> None:
    async def exercise() -> None:
        owner = uuid4()

        class _ToolsOnlyTransport:
            async def list_tools(self) -> list[dict[str, object]]:
                return [{"name": "status", "inputSchema": {"type": "object"}}]

            async def list_widgets(self) -> list[dict[str, object]]:
                return []

            async def list_prompts(self) -> list[dict[str, object]]:
                raise TransportUnavailable("method_not_found")

            async def list_resources(self) -> list[dict[str, object]]:
                raise TransportUnavailable("method_not_found")

            async def list_resource_templates(self) -> list[dict[str, object]]:
                raise TransportUnavailable("method_not_found")

            async def call_tool(self, name, arguments):
                del name, arguments
                return {"ok": True}

        manager = MCPManager(
            InMemoryIntegrationStore(),
            transport_factory=lambda _, _secret: _ToolsOnlyTransport(),
        )
        integration = await manager.register(owner, _http("monitoring"))
        assert [tool.name for tool in await manager.list_tools(owner, integration.id)] == [
            "status"
        ]
        assert await manager.list_prompts(owner, integration.id) == []
        assert await manager.list_resources(owner, integration.id) == []
        assert await manager.list_resource_templates(owner, integration.id) == []

    asyncio.run(exercise())
