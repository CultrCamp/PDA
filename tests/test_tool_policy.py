import asyncio
import time
from dataclasses import replace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from pda_api.tools import install_tools
from pda_persistence.tools import MemoryToolStore
from pda_security.tools import (
    Effect,
    Policy,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolRegistry,
)
from test_auth import ORIGIN, Authenticator, fixture, setup


class Arguments(ToolArguments):
    value: str


def tool_fixture(effect, mode="enforce"):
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
                    reviewed=True,
                ),
                invoke,
            )
        ]
    )
    store = MemoryToolStore()
    service = install_tools(
        app, app.state.auth, store, registry, approval_key=b"s" * 32
    )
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


@pytest.mark.parametrize("mode", ["enforce", "disabled"])
@pytest.mark.parametrize(
    "effect",
    [
        Effect.SERVER_WRITE,
        Effect.EMAIL_WRITE,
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
def test_confirmation_is_required_and_can_be_consumed_only_once(mode):
    app, _, token, _, store, calls = tool_fixture(Effect.DOCUMENT_WRITE, mode)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        if mode == "disabled":
            client.cookies.clear()
        proposal = tool_post(client)
        assert proposal.status_code == 201
        call_id = proposal.json()["id"]
        assert proposal.json()["status"] == "waiting_approval"
        assert tool_post(client, f"/{call_id}/execution").status_code == 409
        approval = tool_post(client, f"/{call_id}/approval")
        assert approval.status_code == 200
        assert approval.json()["authenticated"] == (mode == "enforce")
        body = {
            "tool_id": "fixture",
            "arguments": {"resource_id": "doc-1", "value": "synthetic"},
            "approval_token": approval.json()["approval_token"],
        }
        assert (
            tool_post(client, f"/{call_id}/execution", body).json()["status"]
            == "succeeded"
        )
        assert tool_post(client, f"/{call_id}/execution", body).status_code == 409
        assert len(calls) == 1
        assert [event.event for event in store.audit].count("claimed") == 1
        if mode == "disabled":
            assert all(event.actor_id is None for event in store.audit)


def approved(client):
    proposal = tool_post(client).json()
    call_id = proposal["id"]
    grant = tool_post(client, f"/{call_id}/approval")
    assert grant.status_code == 200
    return call_id, {
        "tool_id": "fixture",
        "arguments": proposal["normalized_arguments"],
        "approval_token": grant.json()["approval_token"],
    }


@pytest.mark.parametrize("mode", ["enforce", "disabled"])
def test_approval_binds_arguments_signature_and_specific_call(mode):
    app, _, token, _, store, calls = tool_fixture(Effect.DOCUMENT_WRITE, mode)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        if mode == "disabled":
            client.cookies.clear()
        call_id, body = approved(client)
        changed = {**body, "arguments": {"resource_id": "doc-1", "value": "changed"}}
        assert tool_post(client, f"/{call_id}/execution", changed).status_code == 403
        for signature in ("forged", "서명"):
            assert (
                tool_post(
                    client,
                    f"/{call_id}/execution",
                    {**body, "approval_token": signature},
                ).status_code
                == 403
            )
        other_id = tool_post(client).json()["id"]
        assert tool_post(client, f"/{other_id}/approval").status_code == 200
        assert tool_post(client, f"/{other_id}/execution", body).status_code == 403
        assert calls == []
        assert tool_post(client, f"/{call_id}/execution", body).status_code == 200
        assert len(calls) == 1
        assert all(
            body["approval_token"] not in event.model_dump_json()
            for event in store.audit
        )
        assert all("synthetic" not in event.model_dump_json() for event in store.audit)


@pytest.mark.parametrize(
    "change", ["policy", "definition", "deny", "expiry", "session"]
)
def test_execution_rechecks_current_authority_and_binding(change, monkeypatch):
    app, _, token, service, _, calls = tool_fixture(Effect.DOCUMENT_WRITE)
    device = Authenticator()
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, device).status_code == 200
        call_id, body = approved(client)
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
            from test_auth import post

            assert post(client, "rotate").status_code == 200
        assert tool_post(client, f"/{call_id}/execution", body).status_code in (
            403,
            409,
        )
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


@pytest.mark.parametrize("effect", [Effect.EMAIL_READ, Effect.SMART_HOME_WRITE])
def test_unverified_mail_reads_and_device_writes_are_denied(effect):
    app, _, token, _, _, calls = tool_fixture(effect)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        assert tool_post(client).status_code == 403
        assert calls == []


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
        call_id, body = approved(client)
        receipt = tool_post(client, f"/{call_id}/execution", body)
        assert receipt.json()["status"] == "unknown"
        assert "secret" not in receipt.text
        assert tool_post(client, f"/{call_id}/execution", body).status_code == 409
        assert len(calls) == 1


@pytest.mark.parametrize("mode", ["enforce", "disabled"])
def test_missing_approval_key_and_rate_limit_do_not_release_effects(mode):
    app, _, token, service, _, calls = tool_fixture(Effect.DOCUMENT_WRITE, mode)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        if mode == "disabled":
            client.cookies.clear()
        call_id = tool_post(client).json()["id"]
        service.signer = None
        assert tool_post(client, f"/{call_id}/approval").status_code == 503
        settings = app.state.auth.settings
        app.state.auth.settings = settings.model_copy(update={"attempt_limit": 1})
        assert tool_post(client).status_code == 429
        assert calls == []


@pytest.mark.parametrize("change", ["role", "scope", "unreviewed", "key"])
def test_server_registry_and_approval_key_changes_are_rechecked(change):
    from pda_security.tools import ApprovalSigner

    app, _, token, service, _, calls = tool_fixture(Effect.DOCUMENT_WRITE)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        call_id, body = approved(client)
        tool = service.registry.tools["fixture"]
        if change == "key":
            service.signer = ApprovalSigner(b"t" * 32)
        else:
            update = (
                {"roles": frozenset()}
                if change == "role"
                else {"resources": frozenset()}
                if change == "scope"
                else {"reviewed": False}
            )
            service.registry = ToolRegistry(
                [replace(tool, definition=tool.definition.model_copy(update=update))]
            )
        assert tool_post(client, f"/{call_id}/execution", body).status_code == 403
        assert calls == []


@pytest.mark.parametrize(
    "mode,expected", [("enforce", "ready"), ("disabled", "waiting_approval")]
)
def test_explicit_user_write_does_not_assume_an_authenticated_owner_when_disabled(
    mode, expected
):
    app, _, token, _, _, calls = tool_fixture(Effect.CALENDAR_WRITE, mode)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        if mode == "disabled":
            client.cookies.clear()
        proposal = tool_post(client).json()
        assert proposal["status"] == expected
        if mode == "disabled":
            assert tool_post(client, f"/{proposal['id']}/execution").status_code == 409
            assert calls == []
