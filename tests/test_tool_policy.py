import asyncio
import json
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import JsonValue

from pda_api.mail_policy import MailPolicyBridge
from pda_api.tools import install_tools
from pda_mail.model import MailAccountCreate
from pda_mail.service import MailAccountService
from pda_mcp.registry import MCPToolArguments
from pda_persistence.mail_memory import InMemoryMailStore
from pda_persistence.tools import MemoryToolStore
from pda_security.permission_filter import (
    MCPPermissionRequest,
    MCPPermissionVerdict,
    PermissionConversationEntry,
    PermissionFilterInvalid,
    PermissionFilterUnavailable,
)
from pda_security.service import ToolService
from pda_security.tools import (
    TOOL_ERROR_MESSAGES,
    Effect,
    PermissionFilterRecord,
    Policy,
    Principal,
    RegisteredTool,
    ToolArguments,
    ToolAudit,
    ToolCall,
    ToolDefinition,
    ToolError,
    ToolRegistry,
    ToolUnavailable,
    Trace,
    content_hash,
)
from test_auth import (
    ORIGIN,
    Authenticator,
    attempt_count,
    complete,
    fixture,
    post,
    setup,
)


class Arguments(ToolArguments):
    value: str


def tool_fixture(effect, mode="enforce", *, enabled=True):
    app, auth_store, token = fixture(mode=mode, attempt_limit=200)
    calls = []

    async def invoke(arguments, context):
        calls.append((arguments.model_dump(), context))
        return {"accepted": True}

    registry = ToolRegistry(
        [
            RegisteredTool(
                ToolDefinition(
                    tool_id="fixture",
                    effect=effect,
                    argument_type=Arguments,
                    roles=frozenset({"owner"}),
                    resources=frozenset({"doc-1"}),
                    enabled=enabled,
                ),
                invoke,
            )
        ]
    )
    store = MemoryToolStore()
    service = install_tools(app, app.state.auth, store, registry)
    return app, auth_store, token, service, store, calls


def tool_post(client, path="", body=None, key=None):
    return client.post(
        "/api/v1/tools/calls" + path,
        json=body
        or {
            "tool_id": "fixture",
            "arguments": {"resource_id": "doc-1", "value": "synthetic"},
        },
        headers={
            "Origin": ORIGIN,
            "X-CSRF-Token": client.cookies.get("__Host-pda-csrf", ""),
            "Idempotency-Key": str(key or uuid4()),
        },
    )


def prepared(client):
    proposal = tool_post(client).json()
    return proposal["id"], {
        "tool_id": "fixture",
        "arguments": proposal["normalized_arguments"],
    }


def legacy_waiting_call(proposal_json: dict) -> dict:
    """Build the exact JSON a v1 approval-waiting call persisted before 0015."""
    legacy = {
        **proposal_json,
        "schema_version": 1,
        "decision": "confirm",
        "status": "waiting_approval",
        "approval": {
            "id": str(uuid4()),
            "expires_at": time.time() + 300,
            "approved_at": time.time(),
            "consumed_at": None,
        },
    }
    for key in ("normalized_arguments",):
        legacy.pop(key, None)
    return legacy


@pytest.mark.parametrize("mode", ["enforce", "disabled"])
@pytest.mark.parametrize(
    "effect",
    [
        Effect.SERVER_WRITE,
        Effect.EMAIL_DELETE,
        Effect.EMAIL_MOVE,
        Effect.PAYMENT,
        Effect.SHELL,
        Effect.DOCKER_SOCKET,
    ],
)
def test_immutable_denials_block_registered_adapters_even_when_auth_disabled(
    mode, effect
):
    app, _, token, _, _, calls = tool_fixture(effect, mode)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        if mode == "disabled":
            client.cookies.clear()
        response = tool_post(client)
        assert response.status_code == 403
        assert response.json()["code"] == "immutable_deny"
        assert calls == []


@pytest.mark.parametrize("mode", ["enforce", "disabled"])
@pytest.mark.parametrize(
    "effect",
    [
        Effect.TASK_DELETE,
        Effect.DOCUMENT_WRITE,
        Effect.MESSAGE_SEND,
        Effect.CALENDAR_WRITE,
        Effect.SMART_HOME_WRITE,
    ],
)
def test_allowed_writes_are_ready_immediately_and_run_only_once(mode, effect):
    app, _, token, _, store, calls = tool_fixture(effect, mode)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        if mode == "disabled":
            client.cookies.clear()
        proposal = tool_post(client)
        assert proposal.status_code == 201
        body = proposal.json()
        assert body["schema_version"] == 2
        assert body["decision"] == "allow"
        assert body["status"] == "ready"
        assert "approval" not in body
        call_id = body["id"]
        assert tool_post(client, f"/{call_id}/approval").status_code == 404
        payload = {
            "tool_id": "fixture",
            "arguments": body["normalized_arguments"],
        }
        receipt = tool_post(client, f"/{call_id}/execution", payload)
        assert receipt.status_code == 200
        assert receipt.json()["status"] == "succeeded"
        again = tool_post(client, f"/{call_id}/execution", payload)
        assert again.status_code == 409
        assert again.json()["code"] == "tool_call_already_claimed"
        assert store.audit[-1].event == "denied"
        assert store.audit[-1].code == "tool_call_already_claimed"
        assert len(calls) == 1
        assert [event.event for event in store.audit].count("claimed") == 1
        assert all("synthetic" not in event.model_dump_json() for event in store.audit)
        assert all(event.schema_version == 2 for event in store.audit)
        if mode == "disabled":
            assert all(event.actor_id is None for event in store.audit)


@pytest.mark.parametrize("mode", ["enforce", "disabled"])
def test_execution_requires_exact_call_arguments_and_rejects_tokens(mode):
    app, _, token, _, store, calls = tool_fixture(Effect.DOCUMENT_WRITE, mode)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        if mode == "disabled":
            client.cookies.clear()
        call_id, body = prepared(client)
        changed = {**body, "arguments": {"resource_id": "doc-1", "value": "changed"}}
        response = tool_post(client, f"/{call_id}/execution", changed)
        assert response.status_code == 403
        assert response.json()["code"] == "tool_arguments_changed"
        assert store.audit[-1].event == "denied"
        assert store.audit[-1].code == "tool_arguments_changed"
        # The removed approval token field is rejected by strict request validation.
        assert (
            tool_post(
                client,
                f"/{call_id}/execution",
                {**body, "approval_token": "forged"},
            ).status_code
            == 422
        )
        other_id = tool_post(client).json()["id"]
        assert tool_post(client, f"/{other_id}/execution", body).status_code == 200
        assert len(calls) == 1
        assert tool_post(client, f"/{call_id}/execution", body).status_code == 200
        assert len(calls) == 2
        assert tool_post(client, f"/{call_id}/execution", body).status_code == 409
        assert store.audit[-1].event == "denied"
        assert store.audit[-1].code == "tool_call_already_claimed"
        assert len(calls) == 2
        assert all("synthetic" not in event.model_dump_json() for event in store.audit)


def test_disabled_tool_is_denied_until_reenabled_then_runs_immediately():
    app, _, token, service, _, calls = tool_fixture(Effect.TASK_DELETE, enabled=False)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        denied = tool_post(client)
        assert denied.status_code == 403
        assert denied.json()["code"] == "tool_disabled"
        tool = service.registry.tools["fixture"]
        service.registry = ToolRegistry(
            [
                replace(
                    tool,
                    definition=tool.definition.model_copy(update={"enabled": True}),
                )
            ]
        )
        proposal = tool_post(client)
        assert proposal.status_code == 201
        assert proposal.json()["status"] == "ready"
        call_id = proposal.json()["id"]
        body = {
            "tool_id": "fixture",
            "arguments": proposal.json()["normalized_arguments"],
        }
        assert tool_post(client, f"/{call_id}/execution", body).status_code == 200
        assert len(calls) == 1


@pytest.mark.parametrize(
    ("change", "expected_code"),
    [
        ("policy", "policy_changed"),
        ("definition", "tool_definition_changed"),
        ("deny", "immutable_deny"),
        ("expiry", "tool_call_expired"),
        ("session", "principal_changed"),
    ],
)
def test_execution_rechecks_current_authority_and_binding(
    change, expected_code, monkeypatch
):
    app, _, token, service, store, calls = tool_fixture(Effect.DOCUMENT_WRITE)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, device).status_code == 200
        call_id, body = prepared(client)
        if change == "policy":
            service.policy = Policy(version=2)
        elif change in ("definition", "deny"):
            tool = service.registry.tools["fixture"]
            definition = tool.definition.model_copy(
                update={"effect": Effect.SERVER_WRITE}
                if change == "deny"
                else {"revision": 2}
            )
            service.registry = ToolRegistry([replace(tool, definition=definition)])
        elif change == "expiry":
            later = time.time() + 301
            monkeypatch.setattr("pda_security.service.time.time", lambda: later)
        else:
            assert post(client, "logout").status_code == 200
            login = post(client, "login-options")
            assert login.status_code == 200
            assert complete(client, login.json(), device).status_code == 200
        assert tool_post(client, f"/{call_id}/execution", body).status_code in (
            403,
            409,
        )
        assert store.audit[-1].event == "denied"
        assert store.audit[-1].code == expected_code
        assert all("synthetic" not in event.model_dump_json() for event in store.audit)
        assert calls == []


@pytest.mark.parametrize("mode", ["enforce", "disabled"])
def test_tool_scope_input_identity_and_database_outage_fail_closed(mode):
    app, auth_store, token, _, store, calls = tool_fixture(Effect.SERVER_READ, mode)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        if mode == "disabled":
            client.cookies.clear()
        wrong_scope = {
            "tool_id": "fixture",
            "arguments": {"resource_id": "other", "value": "synthetic"},
        }
        assert (
            tool_post(client, body=wrong_scope).json()["code"]
            == "resource_scope_denied"
        )
        extra = {
            "tool_id": "fixture",
            "effect": "server_read",
            "role": "owner",
            "arguments": {"resource_id": "doc-1", "value": "x"},
        }
        assert tool_post(client, body=extra).status_code == 422
        assert (
            tool_post(
                client, body={"tool_id": "unregistered", "arguments": {}}
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/api/v1/tools/calls",
                json={"tool_id": "fixture", "arguments": {}},
                headers={
                    "Origin": "https://evil.test",
                    "Idempotency-Key": str(uuid4()),
                },
            ).status_code
            == 403
        )
        store.available = False
        assert tool_post(client).status_code == 503
        store.available = True
        auth_store.available = False
        assert tool_post(client).status_code == 503
        assert calls == []


def test_idempotency_deduplicates_proposals_and_rejects_changed_arguments():
    app, _, token, _, _, calls = tool_fixture(Effect.SERVER_READ)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        key = uuid4()
        first = tool_post(client, key=key).json()
        assert tool_post(client, key=key).json()["id"] == first["id"]
        assert (
            tool_post(
                client,
                key=key,
                body={
                    "tool_id": "fixture",
                    "arguments": {"resource_id": "doc-1", "value": "different"},
                },
            ).status_code
            == 409
        )
        assert (
            tool_post(client, f"/{first['id']}/execution").json()["status"]
            == "succeeded"
        )
        assert tool_post(client, f"/{first['id']}/execution").status_code == 409
        assert len(calls) == 1
        stored = client.get(f"/api/v1/tools/calls/{first['id']}")
        assert stored.status_code == 200
        assert stored.json()["status"] == "succeeded"


def test_mail_reads_require_mcp_transport_and_allow_explicit_mark_read():
    app, _, token, service, _, calls = tool_fixture(Effect.EMAIL_READ)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        response = tool_post(client)
        assert response.status_code == 403
        assert response.json()["code"] == "mail_read_state_not_verified"
        assert calls == []
        tool = service.registry.tools["fixture"]
        # ADR-021: an explicit mark-read MCP tool does not preserve read state,
        # but the MCP path is allowed; account read is enforced by mail policy.
        service.registry = ToolRegistry(
            [
                replace(
                    tool,
                    definition=tool.definition.model_copy(update={"transport": "mcp"}),
                )
            ]
        )
        proposal = tool_post(client)
        assert proposal.status_code == 201
        assert proposal.json()["status"] == "ready"
        # A read-state-preserving MCP reader remains allowed as well.
        service.registry = ToolRegistry(
            [
                replace(
                    tool,
                    definition=tool.definition.model_copy(
                        update={"transport": "mcp", "mail_read_state_preserved": True}
                    ),
                )
            ]
        )
        assert tool_post(client).status_code == 201


class MailArguments(ToolArguments):
    account_id: str
    to: str
    cc: str = ""
    bcc: str = ""


def mail_fixture(
    *,
    access_read: bool = False,
    access_write: bool = True,
    mode: str = "smtp",
    enabled: bool = True,
    allowlist: list[str] | None = None,
    resource_id: str = "doc-1",
):
    """Tool fixture with a real mail store wired to the policy bridge."""
    app, auth_store, token, service, _store, calls = tool_fixture(Effect.EMAIL_WRITE)

    async def invoke(arguments, context):
        calls.append((arguments.model_dump(), context))
        return {"message_id": "synthetic"}

    service.registry = ToolRegistry(
        [
            RegisteredTool(
                ToolDefinition(
                    tool_id="fixture",
                    effect=Effect.EMAIL_WRITE,
                    argument_type=MailArguments,
                    roles=frozenset({"owner"}),
                    resources=frozenset({resource_id}),
                    transport="mcp",
                ),
                invoke,
            )
        ]
    )
    mail_store = InMemoryMailStore()
    mail_service = MailAccountService(mail_store)
    service.mail_send = MailPolicyBridge(mail_service)

    async def seed() -> str:
        owner_id = auth_store.owner_id
        assert owner_id is not None
        account = await mail_service.create_account(
            owner_id,
            MailAccountCreate.model_validate(
                {
                    "label": "work",
                    "mode": mode,
                    "enabled": enabled,
                    "access": {"read": access_read, "write": access_write},
                    "smtp": {"host": "smtp.example.test"},
                    "imap": {"host": "imap.example.test"},
                }
            ),
        )
        for address in allowlist or []:
            await mail_service.add_allowlist(owner_id, address)
        return str(account.id)

    return app, token, mail_service, calls, seed


def mail_post(client, account_id, *, to="ops@example.test", key=None):
    return tool_post(
        client,
        body={
            "tool_id": "fixture",
            "arguments": {
                "resource_id": "doc-1",
                "account_id": account_id,
                "to": to,
            },
        },
        key=key,
    )


def test_email_write_requires_policy_bridge():
    app, _, token, _, _, calls = tool_fixture(Effect.EMAIL_WRITE)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        response = tool_post(client)
        assert response.status_code == 403
        assert response.json()["code"] == "mail_account_access_denied"
        assert calls == []


def test_mail_send_policy_enforces_account_write_and_allowlist():
    app, token, _, calls, seed = mail_fixture(allowlist=["ops@example.test"])
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        account_id = asyncio.run(seed())

        ok = mail_post(client, account_id)
        assert ok.status_code == 201
        call_id = ok.json()["id"]
        payload = {
            "tool_id": "fixture",
            "arguments": ok.json()["normalized_arguments"],
        }
        receipt = tool_post(client, f"/{call_id}/execution", payload)
        assert receipt.status_code == 200
        assert receipt.json()["status"] == "succeeded"
        assert len(calls) == 1

        denied = mail_post(client, account_id, to="intruder@example.test")
        assert denied.status_code == 403
        assert denied.json()["code"] == "mail_recipient_not_allowed"
        assert len(calls) == 1


def test_mail_send_policy_denies_without_write_access_or_allowlist():
    app, token, _, calls, seed = mail_fixture(
        access_write=False, access_read=True, allowlist=["ops@example.test"]
    )
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        account_id = asyncio.run(seed())
        denied = mail_post(client, account_id)
        assert denied.status_code == 403
        assert denied.json()["code"] == "mail_policy_write_not_allowed"
        assert calls == []

    app, token, _, calls, seed = mail_fixture()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        account_id = asyncio.run(seed())
        empty = mail_post(client, account_id)
        assert empty.status_code == 403
        assert empty.json()["code"] == "mail_allowlist_empty"
        assert calls == []


def test_mail_send_policy_enforces_mcp_payload_arguments():
    app, auth_store, token, service, _store, calls = tool_fixture(Effect.EMAIL_WRITE)

    async def invoke(arguments, context):
        calls.append((arguments.model_dump(), context))
        return {"message_id": "synthetic"}

    service.registry = ToolRegistry(
        [
            RegisteredTool(
                ToolDefinition(
                    tool_id="fixture",
                    effect=Effect.EMAIL_WRITE,
                    argument_type=MCPToolArguments,
                    roles=frozenset({"owner"}),
                    resources=frozenset({"doc-1"}),
                    transport="mcp",
                ),
                invoke,
            )
        ]
    )
    mail_service = MailAccountService(InMemoryMailStore())
    service.mail_send = MailPolicyBridge(mail_service)

    async def seed() -> str:
        owner_id = auth_store.owner_id
        assert owner_id is not None
        account = await mail_service.create_account(
            owner_id,
            MailAccountCreate.model_validate(
                {
                    "label": "work",
                    "mode": "smtp_imap",
                    "enabled": True,
                    "access": {"read": False, "write": True},
                    "smtp": {"host": "smtp.example.test"},
                    "imap": {"host": "imap.example.test"},
                }
            ),
        )
        await mail_service.add_allowlist(owner_id, "ops@example.test")
        return str(account.id)

    def payload_post(client, payload):
        return tool_post(
            client,
            body={
                "tool_id": "fixture",
                "arguments": {"resource_id": "doc-1", "payload": payload},
            },
        )

    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        account_id = asyncio.run(seed())
        ok = payload_post(
            client,
            {"account_id": account_id, "to": ["ops@example.test"], "subject": "Hi"},
        )
        assert ok.status_code == 201
        assert ok.json()["status"] == "ready"
        denied = payload_post(
            client,
            {"account_id": account_id, "to": ["intruder@example.test"]},
        )
        assert denied.status_code == 403
        assert denied.json()["code"] == "mail_recipient_not_allowed"
        assert calls == []


def test_audit_persistence_failure_returns_unknown_and_never_reexecutes(monkeypatch):
    app, _, token, _, store, calls = tool_fixture(Effect.DOCUMENT_WRITE)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        call_id, body = prepared(client)
        original = store.transaction
        transactions = 0

        @asynccontextmanager
        async def failing_finish(identifier, owner_id):
            nonlocal transactions
            transactions += 1
            if transactions == 2:
                raise ToolUnavailable
            async with original(identifier, owner_id) as tx:
                yield tx

        monkeypatch.setattr(store, "transaction", failing_finish)
        receipt = tool_post(client, f"/{call_id}/execution", body)
        assert receipt.status_code == 200
        assert receipt.json()["status"] == "unknown"
        assert receipt.json()["error_code"] == "tool_audit_unavailable"
        assert len(calls) == 1
        assert tool_post(client, f"/{call_id}/execution", body).status_code == 409
        assert len(calls) == 1


@pytest.mark.parametrize("failure", ["exception", "timeout"])
def test_uncertain_remote_effect_is_not_reexecuted(failure):
    app, _, token, service, _, calls = tool_fixture(Effect.DOCUMENT_WRITE)
    tool = service.registry.tools["fixture"]

    async def uncertain(arguments, context):
        calls.append((arguments, context))
        if failure == "timeout":
            await asyncio.sleep(0.1)
            return {"too_late": True}
        raise OSError("external secret detail must not be logged")

    service.registry = ToolRegistry([replace(tool, invoke=uncertain)])
    service.timeout = 0.01
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        call_id, body = prepared(client)
        receipt = tool_post(client, f"/{call_id}/execution", body)
        assert receipt.json()["status"] == "unknown"
        assert "secret" not in receipt.text
        assert tool_post(client, f"/{call_id}/execution", body).status_code == 409
        assert len(calls) == 1


def test_tool_rate_limit_uses_tool_bucket_not_auth_attempt_limit():
    app, auth_store, token, _, _, calls = tool_fixture(Effect.DOCUMENT_WRITE)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        settings = app.state.auth.settings
        app.state.auth.settings = settings.model_copy(
            update={"attempt_limit": 1, "tool_limit": 5}
        )
        for _ in range(5):
            assert tool_post(client).status_code == 201
        assert tool_post(client).status_code == 429
        owner_id = auth_store.owner_id
        assert attempt_count(auth_store, f"tool:{owner_id}:prepare") == 5
        assert attempt_count(auth_store, "auth") == 0
        assert calls == []


@pytest.mark.parametrize("mode", ["enforce", "disabled"])
def test_rate_limit_does_not_release_effects(mode):
    app, _, token, _, _, calls = tool_fixture(Effect.DOCUMENT_WRITE, mode)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        if mode == "disabled":
            client.cookies.clear()
        assert tool_post(client).status_code == 201
        settings = app.state.auth.settings
        app.state.auth.settings = settings.model_copy(update={"tool_limit": 1})
        assert tool_post(client).status_code == 429
        assert calls == []


@pytest.mark.parametrize(
    ("change", "expected_code"),
    [
        ("role", "tool_scope_denied"),
        ("scope", "resource_scope_denied"),
        ("disabled", "tool_disabled"),
    ],
)
def test_server_registry_changes_are_rechecked(change, expected_code):
    app, _, token, service, store, calls = tool_fixture(Effect.DOCUMENT_WRITE)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        call_id, body = prepared(client)
        tool = service.registry.tools["fixture"]
        update = (
            {"roles": frozenset()}
            if change == "role"
            else {"resources": frozenset()}
            if change == "scope"
            else {"enabled": False}
        )
        service.registry = ToolRegistry(
            [replace(tool, definition=tool.definition.model_copy(update=update))]
        )
        response = tool_post(client, f"/{call_id}/execution", body)
        assert response.status_code == 403
        assert store.audit[-1].event == "denied"
        assert store.audit[-1].code == expected_code
        assert all("synthetic" not in event.model_dump_json() for event in store.audit)
        assert calls == []


@pytest.mark.parametrize("mode", ["enforce", "disabled"])
def test_explicit_user_write_is_ready_without_extra_approval_when_disabled(mode):
    app, _, token, _, _, calls = tool_fixture(Effect.CALENDAR_WRITE, mode)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        if mode == "disabled":
            client.cookies.clear()
        proposal = tool_post(client).json()
        assert proposal["status"] == "ready"
        assert proposal["decision"] == "allow"
        call_id = proposal["id"]
        body = {
            "tool_id": "fixture",
            "arguments": proposal["normalized_arguments"],
        }
        receipt = tool_post(client, f"/{call_id}/execution", body)
        assert receipt.status_code == 200
        assert receipt.json()["status"] == "succeeded"
        assert len(calls) == 1


def test_legacy_v1_waiting_approval_record_is_readable_but_never_executed():
    app, _, token, _, store, calls = tool_fixture(Effect.DOCUMENT_WRITE)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        proposal = tool_post(client).json()
        call_id = proposal["id"]
        stored = ToolCall.model_validate(legacy_waiting_call(proposal))
        assert stored.schema_version == 1
        assert stored.status == "waiting_approval"
        assert stored.legacy_obsolete is True
        assert str(stored.idempotency_key) == proposal["idempotency_key"]
        assert stored.request_hash == proposal["request_hash"]

        async def downgrade_to_v1() -> None:
            async with store.transaction(stored.id, stored.principal.owner_id) as tx:
                tx.call = stored

        asyncio.run(downgrade_to_v1())
        fetched = client.get(f"/api/v1/tools/calls/{call_id}")
        assert fetched.status_code == 200
        assert fetched.json()["idempotency_key"] == proposal["idempotency_key"]
        body = {
            "tool_id": "fixture",
            "arguments": proposal["normalized_arguments"],
        }
        response = tool_post(client, f"/{call_id}/execution", body)
        assert response.status_code == 409
        assert response.json()["code"] == "legacy_approval_record_obsolete"
        assert calls == []


def test_legacy_v1_records_keep_idempotency_and_terminal_statuses():
    raw_waiting = {
        "schema_version": 1,
        "id": str(uuid4()),
        "principal": {
            "owner_id": str(uuid4()),
            "session_id": None,
            "mode": "disabled",
            "authenticated": False,
            "role": "owner",
            "source": "user",
        },
        "trace": {
            "correlation_id": str(uuid4()),
            "request_id": str(uuid4()),
            "job_id": str(uuid4()),
        },
        "tool_id": "fixture",
        "resource_id": "doc-1",
        "arguments_hash": "a" * 64,
        "definition_hash": "b" * 64,
        "policy_version": 1,
        "idempotency_key": str(uuid4()),
        "request_hash": "c" * 64,
        "decision": "confirm",
        "status": "waiting_approval",
        "created_at": 1.0,
        "expires_at": 2.0,
        "approval": {
            "id": str(uuid4()),
            "expires_at": 2.0,
            "approved_at": 1.5,
            "consumed_at": None,
        },
    }
    parsed = ToolCall.model_validate_json(json.dumps(raw_waiting))
    assert parsed.schema_version == 1
    assert parsed.status == "waiting_approval"
    assert parsed.legacy_obsolete is True
    assert parsed.decision == "allow"
    assert str(parsed.idempotency_key) == raw_waiting["idempotency_key"]
    assert parsed.request_hash == raw_waiting["request_hash"]
    assert "approval" not in parsed.model_dump(mode="json")
    assert "status" not in parsed.binding()

    for status in ("ready", "running", "succeeded", "unknown", "blocked"):
        raw = {**raw_waiting, "status": status}
        raw.pop("approval")
        legacy = ToolCall.model_validate_json(json.dumps(raw))
        assert legacy.status == status
        assert legacy.legacy_obsolete is False
        assert legacy.schema_version == 1
        assert str(legacy.idempotency_key) == raw["idempotency_key"]

    new_call = ToolCall.model_validate(
        {key: value for key, value in raw_waiting.items() if key != "approval"}
        | {"schema_version": 2, "status": "ready", "decision": "allow"}
    )
    assert new_call.schema_version == 2
    assert ToolCall.model_validate_json(new_call.model_dump_json()).status == "ready"


def test_legacy_v1_audit_events_are_accepted_for_reads():
    base = {
        "schema_version": 1,
        "event_id": str(uuid4()),
        "call_id": None,
        "trace": {
            "correlation_id": str(uuid4()),
            "request_id": str(uuid4()),
            "job_id": str(uuid4()),
        },
        "owner_id": str(uuid4()),
        "actor_id": None,
        "session_id": None,
        "mode": "enforce",
        "tool_id": "fixture",
        "resource_hash": None,
        "arguments_hash": None,
        "policy_version": 1,
        "event": "proposed",
        "code": "allow",
        "at": 1.0,
    }
    audit = ToolAudit.model_validate(base)
    assert audit.schema_version == 1
    assert audit.event == "proposed"
    assert audit.role == "owner"
    assert audit.source == "user"
    assert (
        ToolAudit.model_validate(
            {**base, "schema_version": 2, "event": "denied"}
        ).schema_version
        == 2
    )
    # v1 approve() logged "approved"; legacy reads keep it, v2 creation forbids it.
    legacy_approved = ToolAudit.model_validate({**base, "event": "approved"})
    assert legacy_approved.event == "approved"
    assert legacy_approved.schema_version == 1
    with pytest.raises(ValueError):
        ToolAudit.model_validate({**base, "schema_version": 2, "event": "approved"})


def user_mcp_tool_fixture(
    *,
    effect=Effect.USER_MCP,
    enabled=True,
    roles=frozenset({"owner"}),
    tool_id="fixture",
    description="",
    input_schema=None,
):
    calls = []

    async def invoke(arguments, context):
        calls.append((arguments.model_dump(), context))
        return {"accepted": True}

    tool = RegisteredTool(
        ToolDefinition(
            tool_id=tool_id,
            effect=effect,
            argument_type=Arguments,
            roles=roles,
            resources=frozenset({"doc-1"}),
            enabled=enabled,
            transport="mcp",
            input_schema=input_schema,
        ),
        invoke,
        description=description,
    )
    return tool, calls


def principal_for(*, source="agent"):
    return Principal(
        owner_id=uuid4(),
        session_id=uuid4(),
        mode="enforce",
        authenticated=True,
        source=source,
    )


def reader_for(principal):
    async def read(*, revalidate: bool = False):
        del revalidate
        return principal

    return read


def trace_for():
    return Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())


def test_agent_user_mcp_call_fails_closed_without_permission_filter():
    async def exercise():
        tool, calls = user_mcp_tool_fixture()
        store = MemoryToolStore()
        service = ToolService(store, ToolRegistry([tool]))
        assert service.permission_filter is None
        principal = principal_for(source="agent")
        reader = reader_for(principal)
        arguments: dict[str, JsonValue] = {
            "resource_id": "doc-1",
            "value": "synthetic",
        }

        with pytest.raises(ToolError) as prepare_error:
            await service.prepare(reader, trace_for(), "fixture", arguments, uuid4())
        assert prepare_error.value.code == "permission_filter_unavailable"
        assert prepare_error.value.status == 403
        assert calls == []

        # A call bound to the agent still fails closed at check and execute.
        now = time.time()
        trace = trace_for()
        call = ToolCall(
            id=uuid4(),
            principal=principal,
            trace=trace,
            tool_id="fixture",
            resource_id="doc-1",
            arguments_hash=content_hash(arguments),
            definition_hash=tool.definition.fingerprint(),
            policy_version=service.policy.version,
            idempotency_key=uuid4(),
            request_hash="a" * 64,
            decision="allow",
            status="ready",
            created_at=now,
            expires_at=now + 300,
        )
        await store.create(
            call,
            service.audit(principal, trace, "fixture", "proposed", "allow", call=call),
        )
        with pytest.raises(ToolError) as check_error:
            service.check(call, principal, "fixture", arguments)
        assert check_error.value.code == "permission_filter_unavailable"
        with pytest.raises(ToolError) as check_async_error:
            await service.check_async(call, principal, "fixture", arguments)
        assert check_async_error.value.code == "permission_filter_unavailable"
        with pytest.raises(ToolError) as execute_error:
            await service.execute(reader, call.id, "fixture", arguments)
        assert execute_error.value.code == "permission_filter_unavailable"
        assert execute_error.value.status == 403
        assert calls == []
        assert store.calls[call.id].status == "ready"

    asyncio.run(exercise())


def test_user_direct_user_mcp_call_succeeds_without_permission_filter():
    async def exercise():
        tool, calls = user_mcp_tool_fixture()
        service = ToolService(MemoryToolStore(), ToolRegistry([tool]))
        assert service.permission_filter is None
        principal = principal_for(source="user")
        reader = reader_for(principal)
        arguments: dict[str, JsonValue] = {
            "resource_id": "doc-1",
            "value": "synthetic",
        }

        call = await service.prepare(reader, trace_for(), "fixture", arguments, uuid4())
        receipt = await service.execute(reader, call.id, "fixture", arguments)
        assert receipt.status == "succeeded"
        assert receipt.result == {"accepted": True}
        assert len(calls) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("effect", "update", "expected_code"),
    [
        (Effect.SERVER_WRITE, {}, "immutable_deny"),
        (Effect.USER_MCP, {"enabled": False}, "tool_disabled"),
        (Effect.USER_MCP, {"roles": frozenset()}, "tool_scope_denied"),
        (Effect.USER_MCP, {"resources": frozenset()}, "resource_scope_denied"),
    ],
)
def test_policy_denials_take_precedence_over_permission_filter_guard(
    effect, update, expected_code
):
    async def exercise():
        tool, calls = user_mcp_tool_fixture(effect=effect)
        tool = replace(tool, definition=tool.definition.model_copy(update=update))
        service = ToolService(MemoryToolStore(), ToolRegistry([tool]))
        assert service.permission_filter is None
        principal = principal_for(source="agent")
        reader = reader_for(principal)
        arguments: dict[str, JsonValue] = {
            "resource_id": "doc-1",
            "value": "synthetic",
        }

        with pytest.raises(ToolError) as excinfo:
            await service.prepare(
                reader,
                trace_for(),
                "fixture",
                arguments,
                uuid4(),
            )
        assert excinfo.value.code == expected_code
        assert calls == []

    asyncio.run(exercise())


class RecordingPermissionFilter:
    """Stub MCPPermissionFilter that records requests and returns a verdict."""

    def __init__(
        self,
        *,
        filter_version: str = "v1:test",
        verdict: MCPPermissionVerdict | None = None,
        error: Exception | None = None,
    ) -> None:
        self.requests: list[MCPPermissionRequest] = []
        self.filter_version_value = filter_version
        self._verdict = verdict
        self._error = error

    @property
    def filter_version(self) -> str:
        return self.filter_version_value

    async def __call__(self, request: MCPPermissionRequest) -> MCPPermissionVerdict:
        self.requests.append(request)
        if self._error is not None:
            raise self._error
        if self._verdict is not None:
            return self._verdict
        return MCPPermissionVerdict(
            approved=True,
            reason="Allowed.",
            filter_version=self.filter_version_value,
        )


class NonVerdictPermissionFilter(RecordingPermissionFilter):
    async def __call__(self, request: MCPPermissionRequest) -> MCPPermissionVerdict:
        self.requests.append(request)
        return "not-a-verdict"  # type: ignore[return-value]


def test_prepare_evaluates_permission_filter_once_and_execute_does_not_recall():
    async def exercise():
        schema = {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
        }
        tool, calls = user_mcp_tool_fixture(
            tool_id="doc-1.status",
            description="Read status.",
            input_schema=schema,
        )
        permission_filter = RecordingPermissionFilter()
        store = MemoryToolStore()
        service = ToolService(
            store, ToolRegistry([tool]), permission_filter=permission_filter
        )
        principal = principal_for(source="agent")
        reader = reader_for(principal)
        arguments: dict[str, JsonValue] = {
            "resource_id": "doc-1",
            "value": "synthetic",
        }
        context = (
            PermissionConversationEntry(role="user", content="show status"),
            PermissionConversationEntry(role="assistant", content="checking"),
        )
        call = await service.prepare(
            reader,
            trace_for(),
            "doc-1.status",
            arguments,
            uuid4(),
            conversation_context=context,
        )
        assert call.schema_version == 2
        assert call.permission_filter == PermissionFilterRecord(
            decision="approved", filter_version="v1:test"
        )
        assert len(permission_filter.requests) == 1
        request = permission_filter.requests[0]
        assert request.tool_name == "status"
        assert request.description == "Read status."
        assert request.input_schema == schema
        assert request.arguments == {"value": "synthetic"}
        assert request.conversation_context == context
        assert request.current_turn_start is None

        receipt = await service.execute(reader, call.id, "doc-1.status", arguments)
        assert receipt.status == "succeeded"
        assert len(calls) == 1
        assert len(permission_filter.requests) == 1
        stored = await service.get(reader, call.id)
        assert stored.permission_filter == call.permission_filter

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("case", "expected_code"),
    [
        ("denied", "permission_filter_denied"),
        ("invalid", "permission_filter_invalid"),
        ("unavailable", "permission_filter_unavailable"),
        ("unexpected", "permission_filter_unavailable"),
        ("non_verdict", "permission_filter_invalid"),
        ("empty_version", "permission_filter_invalid"),
    ],
)
def test_prepare_denies_fail_closed_on_permission_filter_failures(case, expected_code):
    async def exercise():
        tool, calls = user_mcp_tool_fixture()
        if case == "denied":
            permission_filter: RecordingPermissionFilter = RecordingPermissionFilter(
                verdict=MCPPermissionVerdict(approved=False, reason="Denied.")
            )
        elif case == "invalid":
            permission_filter = RecordingPermissionFilter(
                error=PermissionFilterInvalid()
            )
        elif case == "unavailable":
            permission_filter = RecordingPermissionFilter(
                error=PermissionFilterUnavailable()
            )
        elif case == "unexpected":
            permission_filter = RecordingPermissionFilter(
                error=RuntimeError("synthetic filter failure")
            )
        elif case == "non_verdict":
            permission_filter = NonVerdictPermissionFilter()
        else:
            permission_filter = RecordingPermissionFilter(
                filter_version="",
                verdict=MCPPermissionVerdict(approved=True, reason="Allowed."),
            )
        store = MemoryToolStore()
        service = ToolService(
            store, ToolRegistry([tool]), permission_filter=permission_filter
        )
        principal = principal_for(source="agent")
        reader = reader_for(principal)
        arguments: dict[str, JsonValue] = {
            "resource_id": "doc-1",
            "value": "synthetic",
        }

        with pytest.raises(ToolError) as excinfo:
            await service.prepare(reader, trace_for(), "fixture", arguments, uuid4())
        assert excinfo.value.code == expected_code
        assert excinfo.value.status == 403
        assert calls == []
        assert store.calls == {}
        assert len(store.audit) == 1
        assert store.audit[-1].event == "denied"
        assert store.audit[-1].code == expected_code

    asyncio.run(exercise())


def test_execute_and_check_revalidate_permission_filter_without_recalling():
    async def exercise():
        tool, calls = user_mcp_tool_fixture()
        permission_filter = RecordingPermissionFilter()
        store = MemoryToolStore()
        service = ToolService(
            store, ToolRegistry([tool]), permission_filter=permission_filter
        )
        principal = principal_for(source="agent")
        reader = reader_for(principal)
        arguments: dict[str, JsonValue] = {
            "resource_id": "doc-1",
            "value": "synthetic",
        }

        async def prepare_call():
            call = await service.prepare(
                reader, trace_for(), "fixture", arguments, uuid4()
            )
            permission_filter.requests.clear()
            return call

        async def replace_call(call, **update):
            updated = call.model_copy(update=update)
            async with store.transaction(call.id, principal.owner_id) as tx:
                tx.call = updated
            return updated

        missing = await prepare_call()
        missing = await replace_call(missing, permission_filter=None)
        with pytest.raises(ToolError) as check_error:
            await service.check_async(missing, principal, "fixture", arguments)
        assert check_error.value.code == "permission_filter_denied"
        with pytest.raises(ToolError) as execute_error:
            await service.execute(reader, missing.id, "fixture", arguments)
        assert execute_error.value.code == "permission_filter_denied"
        assert permission_filter.requests == []
        assert calls == []

        denied = await prepare_call()
        denied = await replace_call(
            denied,
            permission_filter=PermissionFilterRecord(
                decision="denied", filter_version="v1:test"
            ),
        )
        with pytest.raises(ToolError) as check_error:
            await service.check_async(denied, principal, "fixture", arguments)
        assert check_error.value.code == "permission_filter_denied"
        with pytest.raises(ToolError) as execute_error:
            await service.execute(reader, denied.id, "fixture", arguments)
        assert execute_error.value.code == "permission_filter_denied"
        assert permission_filter.requests == []
        assert calls == []

        stale = await prepare_call()
        permission_filter.filter_version_value = "v2:test"
        with pytest.raises(ToolError) as check_error:
            await service.check_async(stale, principal, "fixture", arguments)
        assert check_error.value.code == "policy_changed"
        assert check_error.value.status == 409
        with pytest.raises(ToolError) as execute_error:
            await service.execute(reader, stale.id, "fixture", arguments)
        assert execute_error.value.code == "policy_changed"
        assert execute_error.value.status == 409
        assert permission_filter.requests == []
        assert calls == []

    asyncio.run(exercise())


def test_user_source_and_server_read_tools_skip_permission_filter():
    async def exercise():
        permission_filter = RecordingPermissionFilter(
            error=PermissionFilterUnavailable()
        )
        arguments: dict[str, JsonValue] = {
            "resource_id": "doc-1",
            "value": "synthetic",
        }

        user_tool, user_calls = user_mcp_tool_fixture()
        user_service = ToolService(
            MemoryToolStore(),
            ToolRegistry([user_tool]),
            permission_filter=permission_filter,
        )
        user = principal_for(source="user")
        user_reader = reader_for(user)
        user_call = await user_service.prepare(
            user_reader, trace_for(), "fixture", arguments, uuid4()
        )
        assert user_call.permission_filter is None
        user_receipt = await user_service.execute(
            user_reader, user_call.id, "fixture", arguments
        )
        assert user_receipt.status == "succeeded"
        assert len(user_calls) == 1
        assert permission_filter.requests == []

        read_tool, read_calls = user_mcp_tool_fixture(effect=Effect.SERVER_READ)
        read_service = ToolService(
            MemoryToolStore(),
            ToolRegistry([read_tool]),
            permission_filter=permission_filter,
        )
        agent = principal_for(source="agent")
        agent_reader = reader_for(agent)
        read_call = await read_service.prepare(
            agent_reader, trace_for(), "fixture", arguments, uuid4()
        )
        assert read_call.permission_filter is None
        read_receipt = await read_service.execute(
            agent_reader, read_call.id, "fixture", arguments
        )
        assert read_receipt.status == "succeeded"
        assert len(read_calls) == 1
        assert permission_filter.requests == []

    asyncio.run(exercise())


def test_tool_call_permission_filter_json_round_trip():
    now = time.time()
    base = {
        "schema_version": 2,
        "id": str(uuid4()),
        "principal": {
            "owner_id": str(uuid4()),
            "session_id": None,
            "mode": "enforce",
            "authenticated": True,
            "role": "owner",
            "source": "agent",
        },
        "trace": {
            "correlation_id": str(uuid4()),
            "request_id": str(uuid4()),
            "job_id": str(uuid4()),
        },
        "tool_id": "fixture",
        "resource_id": "doc-1",
        "arguments_hash": "a" * 64,
        "definition_hash": "b" * 64,
        "policy_version": 1,
        "idempotency_key": str(uuid4()),
        "request_hash": "c" * 64,
        "decision": "allow",
        "status": "ready",
        "created_at": now,
        "expires_at": now + 300,
    }
    old = ToolCall.model_validate_json(json.dumps(base))
    assert old.schema_version == 2
    assert old.permission_filter is None

    record = PermissionFilterRecord(decision="approved", filter_version="v1:test")
    with_filter = ToolCall.model_validate(
        {**base, "permission_filter": record.model_dump(mode="json")}
    )
    assert with_filter.schema_version == 2
    assert with_filter.permission_filter == record
    restored = ToolCall.model_validate_json(with_filter.model_dump_json())
    assert restored.schema_version == 2
    assert restored.permission_filter == record
    assert "reason" not in restored.model_dump_json()
    assert "usage" not in restored.model_dump_json()
    with pytest.raises(ValueError):
        PermissionFilterRecord.model_validate(
            {"decision": "approved", "filter_version": "v1:test", "reason": "x"}
        )
    with pytest.raises(ValueError):
        PermissionFilterRecord.model_validate(
            {"decision": "approved", "filter_version": "v1:test", "usage": {}}
        )


def test_permission_filter_denied_records_safe_metadata_and_reason():
    async def exercise():
        secret_reason = "Denied: sensitive-model-output-token"
        secret_argument = "synthetic-argument-secret"
        secret_description = "Read status with sensitive-description-marker"
        secret_conversation = "conversation-secret-marker"
        schema = {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
        }
        tool, calls = user_mcp_tool_fixture(
            description=secret_description,
            input_schema=schema,
        )
        verdict = MCPPermissionVerdict(
            approved=False,
            reason=secret_reason,
            filter_version="v1:deny",
        )
        permission_filter = RecordingPermissionFilter(verdict=verdict)
        store = MemoryToolStore()
        service = ToolService(
            store, ToolRegistry([tool]), permission_filter=permission_filter
        )
        principal = principal_for(source="agent")
        reader = reader_for(principal)
        arguments: dict[str, JsonValue] = {
            "resource_id": "doc-1",
            "value": secret_argument,
        }
        context = (
            PermissionConversationEntry(role="user", content=secret_conversation),
        )

        with pytest.raises(ToolError) as excinfo:
            await service.prepare(
                reader,
                trace_for(),
                "fixture",
                arguments,
                uuid4(),
                conversation_context=context,
            )
        error = excinfo.value
        assert error.code == "permission_filter_denied"
        assert error.status == 403
        assert error.reason == secret_reason
        metadata = error.filter_metadata
        assert metadata is not None
        assert metadata["code"] == "permission_filter_denied"
        assert metadata["verdict"] == "denied"
        assert metadata["filter_version"] == "v1:deny"
        latency = metadata["latency_ms"]
        assert isinstance(latency, int)
        assert latency >= 0
        assert "reason" not in metadata
        assert set(metadata) == {"code", "verdict", "filter_version", "latency_ms"}

        audit = store.audit[-1]
        assert audit.event == "denied"
        assert audit.code == "permission_filter_denied"
        assert audit.metadata == {"permission_filter": metadata}
        serialized = audit.model_dump_json()
        for sensitive in (
            secret_reason,
            secret_argument,
            secret_description,
            secret_conversation,
        ):
            assert sensitive not in serialized
        assert calls == []

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("case", "expected_code"),
    [
        ("invalid", "permission_filter_invalid"),
        ("unavailable", "permission_filter_unavailable"),
    ],
)
def test_permission_filter_failures_record_safe_metadata_without_verdict(
    case, expected_code
):
    async def exercise():
        tool, calls = user_mcp_tool_fixture(
            description="description-secret-marker",
        )
        if case == "invalid":
            permission_filter = RecordingPermissionFilter(
                error=PermissionFilterInvalid("invalid-secret-marker")
            )
        else:
            permission_filter = RecordingPermissionFilter(
                error=PermissionFilterUnavailable("unavailable-secret-marker")
            )
        store = MemoryToolStore()
        service = ToolService(
            store, ToolRegistry([tool]), permission_filter=permission_filter
        )
        principal = principal_for(source="agent")
        reader = reader_for(principal)
        arguments: dict[str, JsonValue] = {
            "resource_id": "doc-1",
            "value": "argument-secret-marker",
        }
        context = (
            PermissionConversationEntry(
                role="user", content="conversation-secret-marker"
            ),
        )

        with pytest.raises(ToolError) as excinfo:
            await service.prepare(
                reader,
                trace_for(),
                "fixture",
                arguments,
                uuid4(),
                conversation_context=context,
            )
        error = excinfo.value
        assert error.code == expected_code
        assert error.status == 403
        assert error.reason is None
        metadata = error.filter_metadata
        assert metadata is not None
        assert metadata["code"] == expected_code
        latency = metadata["latency_ms"]
        assert isinstance(latency, int)
        assert latency >= 0
        assert "verdict" not in metadata
        assert "filter_version" not in metadata
        assert set(metadata) == {"code", "latency_ms"}

        audit = store.audit[-1]
        assert audit.event == "denied"
        assert audit.code == expected_code
        assert audit.metadata == {"permission_filter": metadata}
        serialized = audit.model_dump_json()
        for sensitive in (
            "invalid-secret-marker",
            "unavailable-secret-marker",
            "argument-secret-marker",
            "description-secret-marker",
            "conversation-secret-marker",
        ):
            assert sensitive not in serialized
        assert calls == []

    asyncio.run(exercise())


def test_permission_filter_approved_records_safe_metadata_and_notifies_observer():
    async def exercise():
        schema = {
            "type": "object",
            "properties": {"value": {"type": "string"}},
            "required": ["value"],
        }
        tool, calls = user_mcp_tool_fixture(
            tool_id="doc-1.status",
            description="description-secret-marker",
            input_schema=schema,
        )
        permission_filter = RecordingPermissionFilter(filter_version="v1:allow")
        store = MemoryToolStore()
        service = ToolService(
            store, ToolRegistry([tool]), permission_filter=permission_filter
        )
        principal = principal_for(source="agent")
        reader = reader_for(principal)
        arguments: dict[str, JsonValue] = {
            "resource_id": "doc-1",
            "value": "argument-secret-marker",
        }
        context = (
            PermissionConversationEntry(
                role="user", content="conversation-secret-marker"
            ),
        )
        observed: list[dict[str, JsonValue]] = []

        call = await service.prepare(
            reader,
            trace_for(),
            "doc-1.status",
            arguments,
            uuid4(),
            conversation_context=context,
            permission_filter_observer=observed.append,
        )
        assert call.permission_filter == PermissionFilterRecord(
            decision="approved", filter_version="v1:allow"
        )
        assert len(observed) == 1
        metadata = observed[0]
        assert metadata["code"] == "allowed"
        assert metadata["verdict"] == "approved"
        assert metadata["filter_version"] == "v1:allow"
        latency = metadata["latency_ms"]
        assert isinstance(latency, int)
        assert latency >= 0
        assert "reason" not in metadata
        assert set(metadata) == {"code", "verdict", "filter_version", "latency_ms"}

        audit = store.audit[-1]
        assert audit.event == "proposed"
        assert audit.code == "allow"
        assert audit.metadata == {"permission_filter": metadata}
        serialized = audit.model_dump_json()
        for sensitive in (
            "argument-secret-marker",
            "description-secret-marker",
            "conversation-secret-marker",
        ):
            assert sensitive not in serialized
        assert calls == []

        # An observer failure must never affect the prepared call.
        def failing_observer(_metadata: dict[str, JsonValue]) -> None:
            raise RuntimeError("observer failure")

        second = await service.prepare(
            reader,
            trace_for(),
            "doc-1.status",
            arguments,
            uuid4(),
            permission_filter_observer=failing_observer,
        )
        assert second.permission_filter == PermissionFilterRecord(
            decision="approved", filter_version="v1:allow"
        )

    asyncio.run(exercise())


def test_permission_filter_error_messages_are_present_and_korean():
    for code in (
        "permission_filter_denied",
        "permission_filter_invalid",
        "permission_filter_unavailable",
    ):
        message = TOOL_ERROR_MESSAGES.get(code)
        assert isinstance(message, str)
        assert message.strip()
        assert any("\uac00" <= char <= "\ud7a3" for char in message)
