"""Seam: mail MCP settings API - server-owned registration, scoping and policy."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import JsonValue

from pda_agent_runtime.specialist.tools import strip_sensitive_keys
from pda_api.integrations import install_integrations
from pda_api.mail_mcp import MAIL_MCP_TOOL_EFFECTS
from pda_api.mail_policy import MailPolicyBridge
from pda_api.main import create_app
from pda_api.server import server_result_allowlist
from pda_mail.service import MailAccountService
from pda_mcp.catalog import build_owner_tools
from pda_mcp.manager import MCPManager
from pda_mcp.model import Integration
from pda_mcp.registry import MCPToolArguments
from pda_mcp.sources.config import Target
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import MockMCPTransport
from pda_security import redact_allowlisted
from pda_security.tools import (
    Effect,
    Policy,
    Principal,
    ToolArguments,
    ToolDefinition,
    ToolError,
    Trace,
)

ORIGIN = "http://testserver"
EXECUTABLE = "/trusted/scripts/pda-mail-mcp"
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
    for name in MAIL_MCP_TOOL_EFFECTS
]
MAIL_WIDGETS: list[dict[str, object]] = [
    {
        "widget_id": "mail-card",
        "mode": "template",
        "template": "<p>mail</p>",
    }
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


def _mail_app(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    config_path: Path | None = None,
) -> tuple[
    TestClient,
    UUID,
    Any,
    MCPManager,
    dict[UUID, _TrackingTransport],
    Path,
]:
    owner_id = uuid4()

    async def authorize(_request: Any) -> UUID:
        return owner_id

    app = create_app(authorize=authorize, origin=ORIGIN)
    config = config_path if config_path is not None else tmp_path / "config.yaml"
    if config_path is None:
        config.write_text("schema_version: 1\n", encoding="utf-8")
    app.state.install_config_path = config
    monkeypatch.setattr(
        "pda_api.mail_mcp.resolve_mail_mcp_executable", lambda: EXECUTABLE
    )
    registry: dict[UUID, _TrackingTransport] = {}

    def factory(
        integration: Integration, secret: str | None
    ) -> _TrackingTransport:
        del secret
        transport = registry.get(integration.id)
        if transport is None:
            transport = _TrackingTransport(
                tools=MAIL_TOOLS,
                widgets=MAIL_WIDGETS,
                results={name: {"ok": True} for name in MAIL_MCP_TOOL_EFFECTS},
            )
            registry[integration.id] = transport
        return transport

    manager = MCPManager(
        InMemoryIntegrationStore(),
        command_allowlist=frozenset({EXECUTABLE, "python"}),
        transport_factory=factory,
    )
    install_integrations(app, authorize, manager=manager)
    return (
        TestClient(app, base_url=ORIGIN),
        owner_id,
        app,
        manager,
        registry,
        config,
    )


def _headers() -> dict[str, str]:
    return {"Origin": ORIGIN}


def _account_body(**overrides: object) -> dict[str, object]:
    body: dict[str, object] = {
        "label": "work",
        "mode": "smtp_imap",
        "smtp": {
            "host": "smtp.example.test",
            "port": 587,
            "tls": True,
            "username": "sender@example.test",
            "password": "smtp-plaintext-secret",
        },
        "imap": {
            "host": "imap.example.test",
            "port": 993,
            "tls": True,
            "username": "sender@example.test",
            "password": "imap-plaintext-secret",
        },
        "access": {"read": True, "write": False},
    }
    body.update(overrides)
    return body


def _create_account(
    client: TestClient, **overrides: object
) -> dict[str, Any]:
    response = client.post(
        "/api/v1/mail/accounts",
        json=_account_body(**overrides),
        headers=_headers(),
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def _create_mail_mcp(
    client: TestClient, label: str, **overrides: object
) -> dict[str, Any]:
    payload: dict[str, object] = {"label": label}
    payload.update(overrides)
    response = client.post(
        "/api/v1/mail/mcp", json=payload, headers=_headers()
    )
    assert response.status_code == 201, response.text
    body: dict[str, Any] = response.json()
    return body


def _tool_effects(client: TestClient, integration_id: str) -> dict[str, str]:
    response = client.get(f"/api/v1/integrations/{integration_id}/tools")
    assert response.status_code == 200
    return {item["name"]: item["effect"] for item in response.json()["items"]}


def _base_args(config: Path) -> list[str]:
    return ["--transport", "stdio", "--config", str(config.resolve())]


def test_mail_mcp_post_creates_server_owned_stdio_and_discovers_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _owner, _app, _manager, registry, config = _mail_app(
        monkeypatch, tmp_path
    )
    with client:
        _create_account(client)
        created = _create_mail_mcp(client, "mail-all")
        assert created["label"] == "mail-all"
        assert created["kind"] == "mcp_stdio"
        assert created["command"] == EXECUTABLE
        assert created["args"] == _base_args(config)
        assert created["cwd"] is None
        assert created["enabled"] is True
        assert "widget_enabled" not in created
        assert created["config_schema"] == {
            "mail_mcp": True,
            "widget_enabled": False,
            "account_ids": [],
            "tool_effects": dict(MAIL_MCP_TOOL_EFFECTS),
        }
        integration_id = created["id"]
        assert registry[UUID(integration_id)].list_tools_calls == 1
        assert _tool_effects(client, integration_id) == {
            "mail_list_accounts": "email_read",
            "mail_search": "email_read",
            "mail_get": "email_read",
            "mail_mark_read": "email_read",
            "mail_send": "email_write",
        }
        widgets = client.get(f"/api/v1/integrations/{integration_id}/widgets")
        assert widgets.status_code == 200
        assert widgets.json()["items"] == []

        disabled = _create_mail_mcp(client, "mail-off", enabled=False)
        assert disabled["enabled"] is False
        assert _tool_effects(client, disabled["id"]) == {}
        assert UUID(disabled["id"]) not in registry

        duplicate = client.post(
            "/api/v1/mail/mcp",
            json={"label": "mail-all"},
            headers=_headers(),
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["code"] == "integration_label_conflict"


def test_mail_mcp_post_validates_account_scope_and_body(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _owner, _app, _manager, _registry, config = _mail_app(
        monkeypatch, tmp_path
    )
    with client:
        first = _create_account(client)
        second = _create_account(client, label="personal")
        first_id = UUID(first["id"])
        second_id = UUID(second["id"])
        scoped = _create_mail_mcp(
            client,
            "mail-scoped",
            account_ids=[second["id"], first["id"], second["id"]],
        )
        assert scoped["args"] == [
            *_base_args(config),
            "--account-id",
            str(min(first_id, second_id)),
            "--account-id",
            str(max(first_id, second_id)),
        ]
        assert scoped["config_schema"]["account_ids"] == sorted(
            [str(first_id), str(second_id)]
        )

        unknown = client.post(
            "/api/v1/mail/mcp",
            json={"label": "mail-unknown", "account_ids": [str(uuid4())]},
            headers=_headers(),
        )
        assert unknown.status_code == 404

        for payload in (
            {"label": "   "},
            {"label": "mail-extra", "widget_enabled": True},
            {"label": "mail-command", "command": "/bin/sh"},
        ):
            rejected = client.post(
                "/api/v1/mail/mcp", json=payload, headers=_headers()
            )
            assert rejected.status_code == 422


def test_mail_mcp_patch_updates_fields_and_rediscovers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _owner, _app, _manager, registry, config = _mail_app(
        monkeypatch, tmp_path
    )
    with client:
        first = _create_account(client)
        second = _create_account(client, label="personal")
        created = _create_mail_mcp(
            client, "mail-scoped", account_ids=[first["id"]]
        )
        integration_id = created["id"]
        transport = registry[UUID(integration_id)]
        assert created["args"] == [
            *_base_args(config),
            "--account-id",
            first["id"],
        ]
        assert transport.list_tools_calls == 1

        relabeled = client.patch(
            f"/api/v1/mail/mcp/{integration_id}",
            json={"label": "mail-renamed"},
            headers=_headers(),
        )
        assert relabeled.status_code == 200
        assert relabeled.json()["label"] == "mail-renamed"
        assert relabeled.json()["args"] == created["args"]
        assert relabeled.json()["config_schema"] == created["config_schema"]
        assert transport.list_tools_calls == 2

        rescoped = client.patch(
            f"/api/v1/mail/mcp/{integration_id}",
            json={"account_ids": [second["id"]]},
            headers=_headers(),
        )
        assert rescoped.status_code == 200
        assert rescoped.json()["args"] == [
            *_base_args(config),
            "--account-id",
            second["id"],
        ]
        assert rescoped.json()["config_schema"]["account_ids"] == [second["id"]]
        assert transport.list_tools_calls == 3

        unscoped = client.patch(
            f"/api/v1/mail/mcp/{integration_id}",
            json={"account_ids": []},
            headers=_headers(),
        )
        assert unscoped.status_code == 200
        assert unscoped.json()["args"] == _base_args(config)
        assert unscoped.json()["config_schema"]["account_ids"] == []
        assert transport.list_tools_calls == 4

        disabled = client.patch(
            f"/api/v1/mail/mcp/{integration_id}",
            json={"enabled": False},
            headers=_headers(),
        )
        assert disabled.status_code == 200
        assert disabled.json()["enabled"] is False
        assert _tool_effects(client, integration_id) == {}
        enabled = client.patch(
            f"/api/v1/mail/mcp/{integration_id}",
            json={"enabled": True},
            headers=_headers(),
        )
        assert enabled.status_code == 200
        assert enabled.json()["enabled"] is True
        assert set(_tool_effects(client, integration_id)) == set(
            MAIL_MCP_TOOL_EFFECTS
        )
        assert transport.list_tools_calls == 5

        missing_account = client.patch(
            f"/api/v1/mail/mcp/{integration_id}",
            json={"account_ids": [str(uuid4())]},
            headers=_headers(),
        )
        assert missing_account.status_code == 404
        missing_integration = client.patch(
            f"/api/v1/mail/mcp/{uuid4()}",
            json={"label": "x"},
            headers=_headers(),
        )
        assert missing_integration.status_code == 404

        plain = client.post(
            "/api/v1/integrations",
            json={
                "label": "plain",
                "kind": "mcp_stdio",
                "command": "python",
                "args": ["-m", "server"],
            },
            headers=_headers(),
        )
        assert plain.status_code == 201
        not_mail = client.patch(
            f"/api/v1/mail/mcp/{plain.json()['id']}",
            json={"label": "renamed"},
            headers=_headers(),
        )
        assert not_mail.status_code == 422
        assert not_mail.json()["code"] == "not_mail_mcp_integration"


@pytest.mark.parametrize(
    "payload",
    [
        {"command": "/bin/sh"},
        {"args": ["--transport", "http"]},
        {"endpoint": "https://mcp.example.test/mcp"},
        {"cwd": "/srv/mcp"},
        {"secret": "token"},
        {"auth_type": "bearer"},
        {"kind": "mcp_http"},
        {"auth_kind": "bearer"},
        {"widget_enabled": True},
    ],
)
def test_generic_integration_patch_rejects_mail_managed_fields(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: dict[str, object]
) -> None:
    client, _owner, _app, _manager, _registry, _config = _mail_app(
        monkeypatch, tmp_path
    )
    with client:
        created = _create_mail_mcp(client, "mail-a")
        integration_id = created["id"]
        rejected = client.patch(
            f"/api/v1/integrations/{integration_id}",
            json=payload,
            headers=_headers(),
        )
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["code"] == "mail_mcp_managed_fields_immutable"
        current = client.get(f"/api/v1/integrations/{integration_id}").json()
        assert current["command"] == created["command"]
        assert current["args"] == created["args"]
        assert current["config_schema"] == created["config_schema"]
        assert current["enabled"] is True


def test_generic_integration_post_rejects_forged_mail_mcp_config(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _owner, _app, _manager, _registry, _config = _mail_app(
        monkeypatch, tmp_path
    )
    with client:
        rejected = client.post(
            "/api/v1/integrations",
            json={
                "label": "forged-mail",
                "kind": "mcp_stdio",
                "command": "python",
                "args": ["-m", "server"],
                "config_schema": {
                    "mail_mcp": True,
                    "tool_effects": {"any_tool": "email_read"},
                },
            },
            headers=_headers(),
        )
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["code"] == "mail_mcp_managed_fields_immutable"
        listed = client.get("/api/v1/integrations", headers=_headers())
        assert listed.status_code == 200
        assert all(
            item["label"] != "forged-mail" for item in listed.json()["items"]
        )

        # The reserved key is rejected even when its value is not True.
        reserved_false = client.post(
            "/api/v1/integrations",
            json={
                "label": "forged-mail-false",
                "kind": "mcp_stdio",
                "command": "python",
                "args": ["-m", "server"],
                "config_schema": {"mail_mcp": False},
            },
            headers=_headers(),
        )
        assert reserved_false.status_code == 422, reserved_false.text
        assert (
            reserved_false.json()["code"] == "mail_mcp_managed_fields_immutable"
        )


def test_generic_integration_widget_enabled_false_does_not_suppress_widgets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _owner, _app, _manager, _registry, _config = _mail_app(
        monkeypatch, tmp_path
    )
    with client:
        created = client.post(
            "/api/v1/integrations",
            json={
                "label": "widgets-kept",
                "kind": "mcp_http",
                "endpoint": "https://mcp.example.test/mcp",
                "config_schema": {"widget_enabled": False},
            },
            headers=_headers(),
        )
        assert created.status_code == 201, created.text
        integration_id = created.json()["id"]
        widgets = client.get(f"/api/v1/integrations/{integration_id}/widgets")
        assert widgets.status_code == 200
        assert [item["widget_id"] for item in widgets.json()["items"]] == [
            "mail-card"
        ]


@pytest.mark.parametrize(
    "payload",
    [{"label": None}, {"account_ids": None}, {"enabled": None}],
)
def test_mail_mcp_patch_rejects_explicit_null(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, payload: dict[str, object]
) -> None:
    client, _owner, _app, _manager, _registry, _config = _mail_app(
        monkeypatch, tmp_path
    )
    with client:
        created = _create_mail_mcp(client, "mail-a")
        rejected = client.patch(
            f"/api/v1/mail/mcp/{created['id']}",
            json=payload,
            headers=_headers(),
        )
        assert rejected.status_code == 422, rejected.text
        assert rejected.json()["code"] == "invalid_request"
        current = client.get(f"/api/v1/integrations/{created['id']}").json()
        assert current["label"] == "mail-a"
        assert current["enabled"] is True


def test_generic_integration_patch_allows_enabled_toggle_and_delete(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, _owner, _app, _manager, _registry, _config = _mail_app(
        monkeypatch, tmp_path
    )
    with client:
        created = _create_mail_mcp(client, "mail-a")
        integration_id = created["id"]
        disabled = client.patch(
            f"/api/v1/integrations/{integration_id}",
            json={"enabled": False},
            headers=_headers(),
        )
        assert disabled.status_code == 200
        assert disabled.json()["enabled"] is False
        assert _tool_effects(client, integration_id) == {}
        enabled = client.patch(
            f"/api/v1/integrations/{integration_id}",
            json={"enabled": True},
            headers=_headers(),
        )
        assert enabled.status_code == 200
        assert enabled.json()["enabled"] is True
        assert set(_tool_effects(client, integration_id)) == set(
            MAIL_MCP_TOOL_EFFECTS
        )
        relabeled = client.patch(
            f"/api/v1/integrations/{integration_id}",
            json={"label": "mail-generic-rename"},
            headers=_headers(),
        )
        assert relabeled.status_code == 200
        assert relabeled.json()["label"] == "mail-generic-rename"

        plain = client.post(
            "/api/v1/integrations",
            json={
                "label": "plain",
                "kind": "mcp_stdio",
                "command": "python",
                "args": ["-m", "server"],
            },
            headers=_headers(),
        )
        assert plain.status_code == 201
        non_mail = client.patch(
            f"/api/v1/integrations/{plain.json()['id']}",
            json={"widget_enabled": True},
            headers=_headers(),
        )
        assert non_mail.status_code == 422
        assert non_mail.json()["code"] == "invalid_request"

        removed = client.delete(
            f"/api/v1/integrations/{integration_id}", headers=_headers()
        )
        assert removed.status_code == 200
        assert removed.json() == {"deleted": True}
        assert (
            client.get(f"/api/v1/integrations/{integration_id}").status_code
            == 404
        )


def test_two_active_mail_mcp_integrations_isolated_and_policy_enforced(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    client, owner_id, app, manager, registry, config = _mail_app(
        monkeypatch, tmp_path
    )
    with client:
        readable_only = _create_account(
            client, label="read-only", access={"read": True, "write": False}
        )
        send_only = _create_account(
            client,
            label="send-only",
            access={"read": False, "write": True},
        )
        allow = client.post(
            "/api/v1/mail/allowlist",
            json={"address": "ops@example.test"},
            headers=_headers(),
        )
        assert allow.status_code == 201
        first = _create_mail_mcp(
            client, "mail-a", account_ids=[readable_only["id"]]
        )
        second = _create_mail_mcp(client, "mail-b")
        first_id = UUID(first["id"])
        second_id = UUID(second["id"])
        assert registry[first_id].list_tools_calls == 1
        assert registry[second_id].list_tools_calls == 1
        assert first["args"] == [
            *_base_args(config),
            "--account-id",
            readable_only["id"],
        ]
        assert second["args"] == _base_args(config)

        registered = asyncio.run(build_owner_tools(manager, owner_id))
        tool_ids = [tool.definition.tool_id for tool in registered]
        assert len(tool_ids) == len(set(tool_ids))
        assert {f"mail-a.{name}" for name in MAIL_MCP_TOOL_EFFECTS} <= set(
            tool_ids
        )
        assert {f"mail-b.{name}" for name in MAIL_MCP_TOOL_EFFECTS} <= set(
            tool_ids
        )
        effects = {
            tool.definition.tool_id: tool.definition.effect
            for tool in registered
        }
        assert effects["mail-a.mail_search"] is Effect.EMAIL_READ
        assert effects["mail-a.mail_send"] is Effect.EMAIL_WRITE
        assert effects["mail-b.mail_send"] is Effect.EMAIL_WRITE

        async def exercise() -> None:
            by_id = {tool.definition.tool_id: tool for tool in registered}
            trace = Trace(
                correlation_id=uuid4(),
                request_id=uuid4(),
                job_id=uuid4(),
            )
            search_a = by_id["mail-a.mail_search"]
            denied = MCPToolArguments.model_validate(
                {
                    "resource_id": "mail-a",
                    "account_id": send_only["id"],
                }
            )
            with pytest.raises(ToolError) as excinfo:
                await search_a.invoke(denied, trace)
            assert excinfo.value.code == "mail_account_access_denied"
            assert registry[first_id].calls == []
            allowed = MCPToolArguments.model_validate(
                {
                    "resource_id": "mail-a",
                    "account_id": readable_only["id"],
                }
            )
            assert await search_a.invoke(allowed, trace) == {"ok": True}
            assert registry[first_id].calls == [
                (
                    "mail_search",
                    {"account_id": readable_only["id"]},
                )
            ]

            bridge = MailPolicyBridge(MailAccountService(app.state.mail))
            principal = Principal(
                owner_id=owner_id,
                session_id=None,
                mode="enforce",
                authenticated=True,
            )
            policy = Policy()
            send_a = by_id["mail-a.mail_send"]
            read_only_send = MCPToolArguments.model_validate(
                {
                    "resource_id": "mail-a",
                    "account_id": readable_only["id"],
                    "to": "ops@example.test",
                }
            )
            with pytest.raises(ToolError) as excinfo:
                await policy.evaluate_async(
                    send_a.definition,
                    read_only_send,
                    principal,
                    mail_send=bridge,
                )
            assert excinfo.value.code == "mail_policy_write_not_allowed"

            send_b = by_id["mail-b.mail_send"]
            allowed_send = MCPToolArguments.model_validate(
                {
                    "resource_id": "mail-b",
                    "account_id": send_only["id"],
                    "to": ["ops@example.test"],
                }
            )
            assert (
                await policy.evaluate_async(
                    send_b.definition,
                    allowed_send,
                    principal,
                    mail_send=bridge,
                )
                == "allow"
            )
            denied_recipient = MCPToolArguments.model_validate(
                {
                    "resource_id": "mail-b",
                    "account_id": send_only["id"],
                    "to": "intruder@example.test",
                }
            )
            with pytest.raises(ToolError) as excinfo:
                await policy.evaluate_async(
                    send_b.definition,
                    denied_recipient,
                    principal,
                    mail_send=bridge,
                )
            assert excinfo.value.code == "mail_recipient_not_allowed"

            with pytest.raises(ToolError) as excinfo:
                await bridge.authorize_read(
                    owner_id,
                    UUID(send_only["id"]),
                    "mail.search",
                    Target(
                        endpoint="imaps://imap.example.test",
                        address="192.0.2.1",
                        token="imap-plaintext-secret",
                        options={
                            "username": "sender@example.test",
                            "read": "true",
                        },
                    ),
                )
            assert excinfo.value.code == "mail_policy_read_not_allowed"

            read_arguments = MCPToolArguments.model_validate(
                {
                    "resource_id": "mail-a",
                    "account_id": readable_only["id"],
                }
            )
            assert (
                policy.evaluate(
                    search_a.definition, read_arguments, principal
                )
                == "allow"
            )
            non_mcp = search_a.definition.model_copy(
                update={"transport": "stdio"}
            )
            with pytest.raises(ToolError) as excinfo:
                policy.evaluate(non_mcp, read_arguments, principal)
            assert excinfo.value.code == "mail_read_state_not_verified"

            removed_allowlist = await bridge.service.remove_allowlist(
                owner_id, "ops@example.test"
            )
            assert removed_allowlist == []
            with pytest.raises(ToolError) as excinfo:
                await policy.evaluate_async(
                    send_b.definition,
                    allowed_send,
                    principal,
                    mail_send=bridge,
                )
            assert excinfo.value.code == "mail_allowlist_empty"

        asyncio.run(exercise())

        disabled = client.patch(
            f"/api/v1/integrations/{first['id']}",
            json={"enabled": False},
            headers=_headers(),
        )
        assert disabled.status_code == 200
        remaining = {
            tool.definition.tool_id
            for tool in asyncio.run(build_owner_tools(manager, owner_id))
        }
        assert not any(tool_id.startswith("mail-a.") for tool_id in remaining)
        assert {f"mail-b.{name}" for name in MAIL_MCP_TOOL_EFFECTS} <= remaining
        assert (
            client.get(f"/api/v1/integrations/{second['id']}").json()["enabled"]
            is True
        )
        assert set(_tool_effects(client, second["id"])) == set(
            MAIL_MCP_TOOL_EFFECTS
        )

        removed = client.delete(
            f"/api/v1/integrations/{first['id']}", headers=_headers()
        )
        assert removed.status_code == 200
        after_delete = {
            tool.definition.tool_id
            for tool in asyncio.run(build_owner_tools(manager, owner_id))
        }
        assert {f"mail-b.{name}" for name in MAIL_MCP_TOOL_EFFECTS} <= after_delete
        assert (
            client.get(f"/api/v1/integrations/{second['id']}").json()["enabled"]
            is True
        )
        assert set(_tool_effects(client, second["id"])) == set(
            MAIL_MCP_TOOL_EFFECTS
        )


def test_mail_mcp_runtime_errors_are_safe_and_503(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    secret_config = tmp_path / "secret-token-value" / "config.yaml"
    client, _owner, app, _manager, _registry, _config = _mail_app(
        monkeypatch, tmp_path, config_path=secret_config
    )
    with client:
        monkeypatch.setattr(
            "pda_api.mail_mcp.resolve_mail_mcp_executable", lambda: None
        )
        missing_executable = client.post(
            "/api/v1/mail/mcp",
            json={"label": "mail-missing-exe"},
            headers=_headers(),
        )
        assert missing_executable.status_code == 503
        assert (
            missing_executable.json()["code"]
            == "mail_mcp_executable_unavailable"
        )
        assert str(tmp_path) not in missing_executable.text
        assert "secret-token-value" not in missing_executable.text

        monkeypatch.setattr(
            "pda_api.mail_mcp.resolve_mail_mcp_executable",
            lambda: EXECUTABLE,
        )
        missing_config = client.post(
            "/api/v1/mail/mcp",
            json={"label": "mail-missing-config"},
            headers=_headers(),
        )
        assert missing_config.status_code == 503
        assert missing_config.json()["code"] == "mail_mcp_config_unavailable"
        assert str(tmp_path) not in missing_config.text
        assert "secret-token-value" not in missing_config.text

        app.state.install_config_path = tmp_path / "config.yaml"
        (tmp_path / "config.yaml").write_text(
            "schema_version: 1\n", encoding="utf-8"
        )
        account = _create_account(client)
        created = _create_mail_mcp(client, "mail-a")
        integration_id = created["id"]

        app.state.install_config_path = secret_config
        patch_config = client.patch(
            f"/api/v1/mail/mcp/{integration_id}",
            json={"account_ids": [account["id"]]},
            headers=_headers(),
        )
        assert patch_config.status_code == 503
        assert patch_config.json()["code"] == "mail_mcp_config_unavailable"
        assert str(tmp_path) not in patch_config.text
        assert "secret-token-value" not in patch_config.text

        monkeypatch.setattr(
            "pda_api.mail_mcp.resolve_mail_mcp_executable", lambda: None
        )
        patch_executable = client.patch(
            f"/api/v1/mail/mcp/{integration_id}",
            json={"account_ids": [account["id"]]},
            headers=_headers(),
        )
        assert patch_executable.status_code == 503
        assert (
            patch_executable.json()["code"]
            == "mail_mcp_executable_unavailable"
        )
        assert str(tmp_path) not in patch_executable.text
        assert "secret-token-value" not in patch_executable.text


def test_mail_mcp_requires_authentication_and_origin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with TestClient(create_app()) as anonymous:
        assert (
            anonymous.post(
                "/api/v1/mail/mcp", json={"label": "mail"}
            ).status_code
            == 401
        )
        assert (
            anonymous.patch(
                f"/api/v1/mail/mcp/{uuid4()}", json={"label": "mail"}
            ).status_code
            == 401
        )

    client, _owner, _app, _manager, _registry, _config = _mail_app(
        monkeypatch, tmp_path
    )
    with client:
        assert (
            client.post(
                "/api/v1/mail/mcp", json={"label": "mail"}
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/mail/mcp",
                json={"label": "mail"},
                headers={"Origin": "http://evil.example.test"},
            ).status_code
            == 403
        )
        created = _create_mail_mcp(client, "mail")
        integration_id = created["id"]
        assert (
            client.patch(
                f"/api/v1/mail/mcp/{integration_id}",
                json={"label": "renamed"},
            ).status_code
            == 403
        )
        assert (
            client.patch(
                f"/api/v1/mail/mcp/{integration_id}",
                json={"label": "renamed"},
                headers={"Origin": "http://evil.example.test"},
            ).status_code
            == 403
        )


def _mail_result_allowlist(effect: Effect) -> frozenset[str]:
    definition = ToolDefinition(
        tool_id=(
            "mail-a.mail_send"
            if effect is Effect.EMAIL_WRITE
            else "mail-a.mail_search"
        ),
        effect=effect,
        argument_type=ToolArguments,
        transport="mcp",
    )
    allowed = server_result_allowlist(definition, "secretary_read")
    assert allowed is not None
    return allowed


def _redact_mail_result(
    effect: Effect, payload: dict[str, JsonValue]
) -> dict[str, JsonValue]:
    redacted = redact_allowlisted(payload, _mail_result_allowlist(effect))
    return cast(dict[str, JsonValue], strip_sensitive_keys(redacted))


def test_mail_result_allowlist_keeps_account_summary_fields() -> None:
    payload: dict[str, JsonValue] = {
        "accounts": [
            {
                "id": "00000000-0000-0000-0000-000000000001",
                "label": "work",
                "mode": "smtp_imap",
                "enabled": True,
                "access": {"read": True, "write": False},
            }
        ]
    }
    assert _redact_mail_result(Effect.EMAIL_READ, payload) == payload


def test_mail_result_allowlist_keeps_search_fields() -> None:
    payload: dict[str, JsonValue] = {
        "account_id": "00000000-0000-0000-0000-000000000001",
        "folder": "INBOX",
        "messages": [
            {
                "uid": 42,
                "subject": "Synthetic subject",
                "sender": "sender@example.test",
                "to": ["owner@example.test"],
                "date": "Mon, 01 Jan 2027 00:00:00 +0000",
                "snippet": "Synthetic snippet",
            }
        ],
        "truncated": True,
        "omitted": 3,
    }
    assert _redact_mail_result(Effect.EMAIL_READ, payload) == payload


def test_mail_result_allowlist_keeps_message_fields() -> None:
    payload: dict[str, JsonValue] = {
        "account_id": "00000000-0000-0000-0000-000000000001",
        "folder": "INBOX",
        "message": {
            "uid": 7,
            "subject": "Synthetic subject",
            "sender": "sender@example.test",
            "to": ["owner@example.test"],
            "cc": ["cc@example.test"],
            "date": "Mon, 01 Jan 2027 00:00:00 +0000",
            "body_text": "Synthetic body",
            "attachments": [
                {
                    "filename": "report.pdf",
                    "content_type": "application/pdf",
                    "size": 123,
                }
            ],
        },
        "truncated": False,
        "untrusted_data": True,
    }
    assert _redact_mail_result(Effect.EMAIL_READ, payload) == payload


def test_mail_result_allowlist_keeps_mark_read_and_send_fields() -> None:
    mark_read: dict[str, JsonValue] = {
        "account_id": "00000000-0000-0000-0000-000000000001",
        "folder": "INBOX",
        "uid": 7,
        "marked_read": True,
    }
    assert _redact_mail_result(Effect.EMAIL_READ, mark_read) == mark_read
    send: dict[str, JsonValue] = {
        "account_id": "00000000-0000-0000-0000-000000000001",
        "message_id": "<synthetic@example.test>",
        "recipients": ["ops@example.test"],
        "truncated": False,
    }
    assert _redact_mail_result(Effect.EMAIL_WRITE, send) == send


def test_mail_result_allowlist_still_strips_sensitive_keys() -> None:
    payload: dict[str, JsonValue] = {
        "accounts": [
            {
                "id": "00000000-0000-0000-0000-000000000001",
                "label": "work",
                "password": "synthetic-password",
                "access_token": "synthetic-access-token",
                "secret": "synthetic-secret",
            }
        ],
        "message": {
            "uid": 1,
            "body_text": "Synthetic body",
            "password": "synthetic-password",
            "access_token": "synthetic-access-token",
            "secret": "synthetic-secret",
        },
    }
    assert _redact_mail_result(Effect.EMAIL_READ, payload) == {
        "accounts": [
            {
                "id": "00000000-0000-0000-0000-000000000001",
                "label": "work",
            }
        ],
        "message": {"uid": 1, "body_text": "Synthetic body"},
    }
