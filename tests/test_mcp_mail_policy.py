"""Seam: mail MCP metadata, effects, widgets, updates and account scope."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest

from pda_mcp.catalog import build_owner_tools
from pda_mcp.manager import MCPManager, classify_tool_effect
from pda_mcp.model import (
    Integration,
    IntegrationCreate,
    IntegrationKind,
    IntegrationSource,
    IntegrationTransportDenied,
    IntegrationUpdate,
    WidgetMode,
    WidgetSpec,
)
from pda_mcp.registry import MCPToolArguments
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import MockMCPTransport
from pda_security.tools import Effect, ToolError, Trace

MAIL_TOOL_EFFECTS: dict[str, str] = {
    "mail_list_accounts": "email_read",
    "mail_search": "email_read",
    "mail_get": "email_read",
    "mail_mark_read": "email_read",
    "mail_send": "email_write",
}
ACCOUNT_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {"account_id": {"type": "string"}},
}
MAIL_TOOLS: list[dict[str, object]] = [
    {
        "name": name,
        "description": name,
        "inputSchema": (
            {"type": "object"} if name == "mail_list_accounts" else ACCOUNT_SCHEMA
        ),
    }
    for name in MAIL_TOOL_EFFECTS
]


class _TrackingTransport(MockMCPTransport):
    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.list_tools_calls = 0

    async def list_tools(self) -> list[dict[str, object]]:
        self.list_tools_calls += 1
        return await super().list_tools()

    async def call_tool(
        self, name: str, arguments: Mapping[str, Any]
    ) -> dict[str, object]:
        self.calls.append((name, dict(arguments)))
        return await super().call_tool(name, arguments)


def _mail_config(account_ids: list[UUID] | None = None) -> dict[str, object]:
    return {
        "mail_mcp": True,
        "account_ids": [str(item) for item in (account_ids or [])],
        "tool_effects": dict(MAIL_TOOL_EFFECTS),
    }


def _mail_integration(
    *,
    account_ids: list[UUID] | None = None,
    config_schema: dict[str, object] | None = None,
    **overrides: object,
) -> Integration:
    now = datetime.now(UTC)
    data: dict[str, object] = {
        "id": uuid4(),
        "owner_id": uuid4(),
        "label": "mail",
        "kind": IntegrationKind.MCP_STDIO,
        "source": IntegrationSource.USER,
        "command": "python",
        "args": ("--transport", "stdio"),
        "enabled": True,
        "config_schema": (
            config_schema if config_schema is not None else _mail_config(account_ids)
        ),
        "created_at": now,
        "updated_at": now,
    }
    data.update(overrides)
    return Integration.model_validate(data)


def _mail_create(
    label: str,
    *,
    account_ids: list[UUID] | None = None,
    config_schema: dict[str, object] | None = None,
    enabled: bool = True,
) -> IntegrationCreate:
    return IntegrationCreate(
        label=label,
        kind=IntegrationKind.MCP_STDIO,
        command="python",
        args=("--transport", "stdio"),
        enabled=enabled,
        config_schema=(
            config_schema if config_schema is not None else _mail_config(account_ids)
        ),
    )


def _manager_with_transports() -> tuple[
    MCPManager, dict[UUID, _TrackingTransport]
]:
    registry: dict[UUID, _TrackingTransport] = {}

    def factory(
        integration: Integration, secret: str | None
    ) -> _TrackingTransport:
        del secret
        transport = registry.get(integration.id)
        if transport is None:
            transport = _TrackingTransport(
                tools=MAIL_TOOLS,
                results={name: {"ok": True} for name in MAIL_TOOL_EFFECTS},
            )
            registry[integration.id] = transport
        return transport

    manager = MCPManager(
        InMemoryIntegrationStore(),
        command_allowlist=frozenset({"python", "python3"}),
        transport_factory=factory,
    )
    return manager, registry


def test_mail_mcp_tool_effect_classification() -> None:
    mail = _mail_integration()
    for name in (
        "mail_list_accounts",
        "mail_search",
        "mail_get",
        "mail_mark_read",
    ):
        assert (
            classify_tool_effect(mail, name, "server_read") is Effect.EMAIL_READ
        )
    assert classify_tool_effect(mail, "mail_send", "server_read") is (
        Effect.EMAIL_WRITE
    )
    # Unknown or unlisted tools fail closed.
    assert classify_tool_effect(mail, "unknown_tool", "email_read") is (
        Effect.SERVER_WRITE
    )

    invalid = _mail_integration(
        config_schema={
            **_mail_config(),
            "tool_effects": {
                "mail_search": "not-an-effect",
                "mail_get": "server_read",
            },
        }
    )
    assert classify_tool_effect(invalid, "mail_search", "email_read") is (
        Effect.SERVER_WRITE
    )
    assert classify_tool_effect(invalid, "mail_get", "email_read") is (
        Effect.SERVER_WRITE
    )
    assert classify_tool_effect(invalid, "mail_send", "email_write") is (
        Effect.SERVER_WRITE
    )

    missing = _mail_integration(config_schema={"mail_mcp": True})
    assert classify_tool_effect(missing, "mail_search", "email_read") is (
        Effect.SERVER_WRITE
    )

    # Defense in depth: mail tool_effects only apply to STDIO mail MCPs.
    non_stdio_mail = _mail_integration(
        kind=IntegrationKind.MCP_HTTP,
        endpoint="https://mcp.example.test/mcp",
        command=None,
        args=(),
    )
    assert classify_tool_effect(non_stdio_mail, "mail_search", "email_read") is (
        Effect.USER_MCP
    )

    # Non-mail integrations keep their existing classification behavior.
    user = _mail_integration(
        label="user",
        config_schema={"tool_effects": {"status": "email_read"}},
    )
    assert classify_tool_effect(user, "status", "server_read") is Effect.USER_MCP
    bundled = _mail_integration(
        label="bundled",
        source=IntegrationSource.BUNDLED,
        config_schema={"tool_effects": {"status": "server_read"}},
    )
    assert classify_tool_effect(bundled, "status", "email_read") is (
        Effect.SERVER_READ
    )


def test_mail_mcp_refresh_suppresses_and_clears_widgets() -> None:
    async def exercise() -> None:
        generated: list[str] = []
        widget_discovery: list[str] = []

        async def discover(integration, config):
            del integration, config
            return [
                {
                    "name": "mail_search",
                    "inputSchema": ACCOUNT_SCHEMA,
                    "outputSchema": {"type": "object"},
                }
            ]

        async def discover_widgets(integration, config):
            del config
            widget_discovery.append(str(integration.id))
            return [
                {
                    "widget_id": "mcp-card",
                    "mode": "template",
                    "template": "<p>mcp</p>",
                }
            ]

        def generator(integration, tool):
            del integration
            generated.append(tool.name)
            return "<p>generated</p>"

        manager = MCPManager(
            InMemoryIntegrationStore(),
            command_allowlist=frozenset({"python"}),
            widget_generator=generator,
        )
        manager.discover = discover
        manager.discover_widgets = discover_widgets
        owner = uuid4()
        created = await manager.register(
            owner, _mail_create("mail-a", enabled=False), allow_mail_managed=True
        )
        await manager.repository.replace_widgets(
            owner,
            created.id,
            [
                WidgetSpec(
                    widget_id="mcp-card",
                    mode=WidgetMode.TEMPLATE,
                    template="<p>existing</p>",
                )
            ],
        )
        enabled = await manager.update(
            owner, created.id, IntegrationUpdate(enabled=True)
        )
        assert enabled.enabled is True
        assert await manager.list_widgets(owner, created.id) == []
        assert widget_discovery == []
        assert generated == []

    asyncio.run(exercise())


def test_widget_enabled_false_does_not_suppress_non_mail_widgets() -> None:
    async def exercise() -> None:
        generated: list[str] = []
        widget_discovery: list[str] = []

        async def discover(integration, config):
            del integration, config
            return [
                {
                    "name": "status",
                    "inputSchema": {"type": "object"},
                    "outputSchema": {"type": "object"},
                }
            ]

        async def discover_widgets(integration, config):
            del config
            widget_discovery.append(str(integration.id))
            return [
                {
                    "widget_id": "mcp-card",
                    "mode": "template",
                    "template": "<p>mcp</p>",
                }
            ]

        def generator(integration, tool):
            del integration
            generated.append(tool.name)
            return "<p>generated</p>"

        manager = MCPManager(
            InMemoryIntegrationStore(),
            widget_generator=generator,
        )
        manager.discover = discover
        manager.discover_widgets = discover_widgets
        owner = uuid4()
        created = await manager.register(
            owner,
            IntegrationCreate(
                label="no-widgets",
                kind=IntegrationKind.MCP_HTTP,
                endpoint="https://mcp.example.test/mcp",
                config_schema={"widget_enabled": False},
            ),
        )
        widgets = await manager.list_widgets(owner, created.id)
        assert {widget.widget_id for widget in widgets} == {
            "mcp-card",
            "tool.status",
        }
        assert widget_discovery == [str(created.id)]
        assert generated == ["status"]

    asyncio.run(exercise())


def test_register_rejects_client_forged_mail_mcp_config() -> None:
    async def exercise() -> None:
        manager, transports = _manager_with_transports()
        owner = uuid4()
        with pytest.raises(IntegrationTransportDenied) as excinfo:
            await manager.register(
                owner,
                IntegrationCreate(
                    label="forged-mail",
                    kind=IntegrationKind.MCP_STDIO,
                    command="python",
                    args=("--transport", "stdio"),
                    config_schema={
                        "mail_mcp": True,
                        "tool_effects": {"any_tool": "email_read"},
                    },
                ),
            )
        assert excinfo.value.code == "mail_mcp_managed_fields_immutable"
        assert await manager.list_integrations(owner) == []
        assert transports == {}

        # The reserved key is rejected even when its value is not True.
        with pytest.raises(IntegrationTransportDenied) as excinfo:
            await manager.register(
                owner,
                IntegrationCreate(
                    label="forged-mail-false",
                    kind=IntegrationKind.MCP_STDIO,
                    command="python",
                    args=("--transport", "stdio"),
                    config_schema={"mail_mcp": False},
                ),
            )
        assert excinfo.value.code == "mail_mcp_managed_fields_immutable"
        assert await manager.list_integrations(owner) == []

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "patch",
    [
        {"command": "python3"},
        {"args": ("--transport", "stdio", "--other")},
        {"endpoint": "https://mcp.example.test/mcp"},
        {"cwd": "/srv/mcp"},
        {"secret": "token"},
        {"clear_secret": True},
        {"auth_type": "bearer"},
        {"auth_header": "Authorization"},
        {"oauth2_token_url": "https://auth.example.test/token"},
        {"oauth2_client_id": "client-id"},
        {"oauth2_authorization_url": "https://auth.example.test/authorize"},
        {"oauth2_scope": "mcp.read"},
    ],
)
def test_generic_update_rejects_mail_managed_fields(
    patch: dict[str, object],
) -> None:
    async def exercise() -> None:
        manager, _transports = _manager_with_transports()
        owner = uuid4()
        created = await manager.register(
            owner, _mail_create("mail-a"), allow_mail_managed=True
        )
        with pytest.raises(IntegrationTransportDenied) as excinfo:
            await manager.update(
                owner, created.id, IntegrationUpdate.model_validate(patch)
            )
        assert excinfo.value.code == "mail_mcp_managed_fields_immutable"
        current = await manager.get(owner, created.id)
        assert current.command == created.command
        assert current.args == created.args
        assert current.config_schema == created.config_schema
        assert current.enabled is True

    asyncio.run(exercise())


def test_generic_update_allows_mail_label_and_enabled() -> None:
    async def exercise() -> None:
        manager, _transports = _manager_with_transports()
        owner = uuid4()
        created = await manager.register(
            owner, _mail_create("mail-a"), allow_mail_managed=True
        )
        relabeled = await manager.update(
            owner, created.id, IntegrationUpdate(label="mail-renamed")
        )
        assert relabeled.label == "mail-renamed"
        disabled = await manager.update(
            owner, created.id, IntegrationUpdate(enabled=False)
        )
        assert disabled.enabled is False
        assert await manager.list_tools(owner, created.id) == []
        enabled = await manager.update(
            owner, created.id, IntegrationUpdate(enabled=True)
        )
        assert enabled.enabled is True
        assert {
            tool.name for tool in await manager.list_tools(owner, created.id)
        } == set(MAIL_TOOL_EFFECTS)

    asyncio.run(exercise())


def test_update_allow_mail_managed_updates_args_config_and_rediscovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def exercise() -> None:
        closed: list[UUID] = []
        monkeypatch.setattr(
            "pda_mcp.manager.close_integration_transport",
            lambda integration: closed.append(integration.id),
        )
        manager, transports = _manager_with_transports()
        owner = uuid4()
        account_a = uuid4()
        account_b = uuid4()
        created = await manager.register(
            owner,
            _mail_create("mail-a", account_ids=[account_a]),
            allow_mail_managed=True,
        )
        transport = transports[created.id]
        assert transport.list_tools_calls == 1

        new_args = (
            "--transport",
            "stdio",
            "--config",
            "/etc/pda/mail.yaml",
            "--account-id",
            str(account_b),
        )
        updated = await manager.update(
            owner,
            created.id,
            IntegrationUpdate(args=new_args),
            config_schema=_mail_config([account_b]),
            allow_mail_managed=True,
        )
        assert updated.args == new_args
        assert updated.config_schema == _mail_config([account_b])
        assert closed == [created.id]
        assert transport.list_tools_calls == 2
        effects = {
            tool.name: tool.effect
            for tool in await manager.list_tools(owner, created.id)
        }
        assert effects["mail_search"] is Effect.EMAIL_READ
        assert effects["mail_send"] is Effect.EMAIL_WRITE

        closed.clear()
        updated_again = await manager.update(
            owner,
            created.id,
            IntegrationUpdate(),
            config_schema=_mail_config([account_a]),
            allow_mail_managed=True,
        )
        assert updated_again.config_schema == _mail_config([account_a])
        assert closed == [created.id]
        assert transport.list_tools_calls == 3

    asyncio.run(exercise())


def test_two_active_mail_integrations_have_distinct_tool_ids_and_isolation() -> None:
    async def exercise() -> None:
        manager, transports = _manager_with_transports()
        owner = uuid4()
        first = await manager.register(
            owner, _mail_create("mail-a"), allow_mail_managed=True
        )
        second = await manager.register(
            owner, _mail_create("mail-b"), allow_mail_managed=True
        )

        tools = await build_owner_tools(manager, owner)
        tool_ids = [tool.definition.tool_id for tool in tools]
        assert len(tool_ids) == len(set(tool_ids))
        assert {f"mail-a.{name}" for name in MAIL_TOOL_EFFECTS} <= set(tool_ids)
        assert {f"mail-b.{name}" for name in MAIL_TOOL_EFFECTS} <= set(tool_ids)
        effects = {
            tool.definition.tool_id: tool.definition.effect for tool in tools
        }
        assert effects["mail-a.mail_search"] is Effect.EMAIL_READ
        assert effects["mail-b.mail_send"] is Effect.EMAIL_WRITE

        await manager.update(
            owner, first.id, IntegrationUpdate(enabled=False)
        )
        remaining = {
            tool.definition.tool_id
            for tool in await build_owner_tools(manager, owner)
        }
        assert not any(tool_id.startswith("mail-a.") for tool_id in remaining)
        assert {f"mail-b.{name}" for name in MAIL_TOOL_EFFECTS} <= remaining
        assert (await manager.get(owner, second.id)).enabled is True
        assert len(await manager.list_tools(owner, second.id)) == len(
            MAIL_TOOL_EFFECTS
        )

        await manager.remove(owner, first.id)
        after_delete = {
            tool.definition.tool_id
            for tool in await build_owner_tools(manager, owner)
        }
        assert {f"mail-b.{name}" for name in MAIL_TOOL_EFFECTS} <= after_delete
        assert (await manager.get(owner, second.id)).enabled is True
        assert transports[second.id].list_tools_calls >= 1

    asyncio.run(exercise())


def test_call_tool_revalidates_mail_account_scope_before_transport() -> None:
    async def exercise() -> None:
        manager, transports = _manager_with_transports()
        owner = uuid4()
        allowed = uuid4()
        denied = uuid4()
        created = await manager.register(
            owner,
            _mail_create("mail-a", account_ids=[allowed]),
            allow_mail_managed=True,
        )
        transport = transports[created.id]
        tools = {
            tool.name: tool
            for tool in await manager.list_tools(owner, created.id)
        }

        async def call(
            name: str, arguments: dict[str, object]
        ) -> object:
            return await manager.call_tool(
                owner,
                created.id,
                name,
                arguments,
                expected_integration=created,
                expected_tool=tools[name],
                expected_effect=classify_tool_effect(
                    created, name, tools[name].effect
                ),
            )

        bad_arguments: list[dict[str, object]] = [
            {"account_id": str(denied)},
            {"account_id": "not-a-uuid"},
            {},
        ]
        for arguments in bad_arguments:
            with pytest.raises(ToolError) as excinfo:
                await call("mail_search", arguments)
            assert excinfo.value.code == "mail_account_access_denied"
        assert transport.calls == []

        assert await call("mail_search", {"account_id": str(allowed)}) == {
            "ok": True
        }
        assert transport.calls == [
            ("mail_search", {"account_id": str(allowed)})
        ]

        # mail_list_accounts needs no account_id when within scope, but an
        # out-of-scope account_id is denied even on non-account tools.
        assert await call("mail_list_accounts", {}) == {"ok": True}
        with pytest.raises(ToolError) as excinfo:
            await call("mail_list_accounts", {"account_id": str(denied)})
        assert excinfo.value.code == "mail_account_access_denied"
        assert len(transport.calls) == 2

        # Empty account_ids means every owner account is allowed.
        unscoped = await manager.register(
            owner,
            _mail_create("mail-all", account_ids=[]),
            allow_mail_managed=True,
        )
        unscoped_tools = {
            tool.name: tool
            for tool in await manager.list_tools(owner, unscoped.id)
        }
        result = await manager.call_tool(
            owner,
            unscoped.id,
            "mail_get",
            {"account_id": str(denied)},
            expected_integration=unscoped,
            expected_tool=unscoped_tools["mail_get"],
            expected_effect=Effect.EMAIL_READ,
        )
        assert result == {"ok": True}
        assert transports[unscoped.id].calls[-1] == (
            "mail_get",
            {"account_id": str(denied)},
        )

    asyncio.run(exercise())


def test_mail_scope_with_malformed_stored_account_ids_fails_closed() -> None:
    async def exercise() -> None:
        manager, transports = _manager_with_transports()
        owner = uuid4()
        created = await manager.register(
            owner,
            _mail_create(
                "mail-bad",
                config_schema={
                    "mail_mcp": True,
                    "account_ids": ["not-a-uuid"],
                    "tool_effects": dict(MAIL_TOOL_EFFECTS),
                },
            ),
            allow_mail_managed=True,
        )
        tools = {
            tool.name: tool
            for tool in await manager.list_tools(owner, created.id)
        }
        with pytest.raises(ToolError) as excinfo:
            await manager.call_tool(
                owner,
                created.id,
                "mail_list_accounts",
                {},
                expected_integration=created,
                expected_tool=tools["mail_list_accounts"],
                expected_effect=Effect.EMAIL_READ,
            )
        assert excinfo.value.code == "mail_account_access_denied"
        assert transports[created.id].calls == []

    asyncio.run(exercise())


def test_catalog_wrapper_rejects_out_of_scope_mail_account_id() -> None:
    async def exercise() -> None:
        manager, transports = _manager_with_transports()
        owner = uuid4()
        allowed = uuid4()
        denied = uuid4()
        created = await manager.register(
            owner,
            _mail_create("mail-a", account_ids=[allowed]),
            allow_mail_managed=True,
        )
        transport = transports[created.id]
        registered = {
            tool.definition.tool_id: tool
            for tool in await build_owner_tools(manager, owner)
        }
        tool = registered["mail-a.mail_search"]
        trace = Trace(
            correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4()
        )
        denied_arguments = MCPToolArguments.model_validate(
            {"resource_id": "mail-a", "account_id": str(denied)}
        )
        with pytest.raises(ToolError) as excinfo:
            await tool.invoke(denied_arguments, trace)
        assert excinfo.value.code == "mail_account_access_denied"
        assert transport.calls == []

        allowed_arguments = MCPToolArguments.model_validate(
            {"resource_id": "mail-a", "account_id": str(allowed)}
        )
        assert await tool.invoke(allowed_arguments, trace) == {"ok": True}
        assert transport.calls == [
            ("mail_search", {"account_id": str(allowed)})
        ]

    asyncio.run(exercise())
