import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from pda_security.tools import Effect, ToolRegistry
from test_auth import ORIGIN, Authenticator, setup
from test_tool_policy import prepared, tool_fixture, tool_post


@pytest.mark.parametrize(
    ("change", "expected_code"),
    [
        ("expiry", "tool_call_expired"),
        ("definition", "tool_definition_changed"),
    ],
)
def test_authority_changes_during_auth_revalidation_prevent_dispatch(
    change, expected_code, monkeypatch
):
    app, _, token, service, store, calls = tool_fixture(Effect.DOCUMENT_WRITE)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        call_id, body = prepared(client)
        original = app.state.auth.authorize
        now = time.time()
        clock = [now]
        monkeypatch.setattr("pda_security.service.time.time", lambda: clock[0])

        async def delayed(request, *, revalidate=False, purpose="api"):
            principal = await original(request, revalidate=revalidate, purpose=purpose)
            if revalidate:
                if change == "expiry":
                    clock[0] = now + 301
                else:
                    tool = service.registry.tools["fixture"]
                    service.registry = ToolRegistry(
                        [
                            replace(
                                tool,
                                definition=tool.definition.model_copy(
                                    update={"revision": 2}
                                ),
                            )
                        ]
                    )
            return principal

        monkeypatch.setattr(app.state.auth, "authorize", delayed)
        assert tool_post(client, f"/{call_id}/execution", body).status_code in (
            403,
            409,
        )
        assert store.audit[-1].event == "denied"
        assert store.audit[-1].code == expected_code
        assert all("synthetic" not in event.model_dump_json() for event in store.audit)
        assert calls == []


@pytest.mark.parametrize(
    ("change", "expected_code"),
    [
        ("expiry", "tool_call_expired"),
        ("definition", "tool_definition_changed"),
        ("disabled", "tool_disabled"),
    ],
)
def test_authority_changes_while_claim_commits_block_dispatch(
    change, expected_code, monkeypatch
):
    app, _, token, service, store, calls = tool_fixture(Effect.DOCUMENT_WRITE)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        call_id, body = prepared(client)
        transaction = store.transaction
        now = time.time()
        clock = [now]
        monkeypatch.setattr("pda_security.service.time.time", lambda: clock[0])

        @asynccontextmanager
        async def delayed_commit(identifier, owner_id):
            async with transaction(identifier, owner_id) as tx:
                yield tx
            if tx.call.status == "running":
                if change == "expiry":
                    clock[0] = now + 301
                elif change == "disabled":
                    tool = service.registry.tools["fixture"]
                    service.registry = ToolRegistry(
                        [
                            replace(
                                tool,
                                definition=tool.definition.model_copy(
                                    update={"enabled": False}
                                ),
                            )
                        ]
                    )
                else:
                    tool = service.registry.tools["fixture"]
                    service.registry = ToolRegistry(
                        [
                            replace(
                                tool,
                                definition=tool.definition.model_copy(
                                    update={"revision": 2}
                                ),
                            )
                        ]
                    )

        monkeypatch.setattr(store, "transaction", delayed_commit)
        assert tool_post(client, f"/{call_id}/execution", body).status_code in (
            403,
            409,
        )
        assert store.audit[-1].event == "denied"
        assert store.audit[-1].code == expected_code
        assert all("synthetic" not in event.model_dump_json() for event in store.audit)
        assert calls == []
        state = client.get(f"/api/v1/tools/calls/{call_id}")
        assert state.json()["status"] == "blocked"
        assert tool_post(client, f"/{call_id}/execution", body).status_code in (
            403,
            409,
        )
        assert calls == []


def test_unexpected_revalidation_failure_after_claim_is_execution_blocked():
    app, _, token, service, store, calls = tool_fixture(Effect.DOCUMENT_WRITE)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        call_id, body = prepared(client)

    call = store.calls[next(iter(store.calls))]
    assert str(call.id) == call_id
    revalidations = 0

    async def reader(*, revalidate=False):
        nonlocal revalidations
        if revalidate:
            revalidations += 1
            if revalidations == 1:
                return call.principal
            raise RuntimeError("synthetic-free-form-exception-272")
        return call.principal

    with pytest.raises(RuntimeError):
        asyncio.run(service.execute(reader, call.id, "fixture", body["arguments"]))

    assert calls == []
    assert store.audit[-1].event == "denied"
    assert store.audit[-1].code == "execution_blocked"
    assert all(
        "synthetic-free-form-exception-272" not in event.model_dump_json()
        for event in store.audit
    )
    assert all("synthetic" not in event.model_dump_json() for event in store.audit)
