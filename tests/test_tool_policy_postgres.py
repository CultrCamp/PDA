import asyncio
import time
from pathlib import Path
from uuid import uuid4

import httpx2
import pytest
from alembic import command
from sqlalchemy import func, insert, select, text
from sqlalchemy.exc import IntegrityError

from pda_api.auth import AuthSettings, install_auth
from pda_api.main import create_app
from pda_api.tools import install_tools
from pda_persistence.alembic_runner import (
    apply_migrations,
    head_revision,
    migration_config,
)
from pda_persistence.auth_store import MemoryNormalizedAuthStore
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.schema import owner, tool_audit, tool_call
from pda_persistence.tools import PostgresToolStore
from pda_security.tools import (
    Effect,
    Principal,
    RegisteredTool,
    ToolAudit,
    ToolCall,
    ToolDefinition,
    ToolRegistry,
    Trace,
)
from test_auth import ORIGIN, Authenticator
from test_tool_policy import Arguments


@pytest.mark.parametrize("mode", ["enforce", "disabled"])
def test_postgres_execution_claims_once_across_api_instances_and_restart(
    mode, postgres_dsn: str
):
    dsn = postgres_dsn
    asyncio.run(exercise(dsn, mode))


def test_postgres_v1_tool_records_coexist_with_v2_after_migration_0015(
    postgres_dsn: str,
):
    dsn = postgres_dsn
    asyncio.run(exercise_legacy_rows(dsn))


def test_migration_0028_drops_stale_legacy_schema_version_checks(
    postgres_dsn: str,
):
    dsn = postgres_dsn
    asyncio.run(exercise_stale_legacy_constraints(dsn))


async def exercise_stale_legacy_constraints(dsn: str) -> None:
    # Reproduce a database migrated with the pre-fix 0015: the widened
    # constraints exist, but the v1-only constraints were never dropped.
    await upgrade_to(dsn, "c3f8a1d6e4b7")  # 0027_chat_attachments
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    owner_id = uuid4()
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
            await _claim_legacy_owner(session, owner_id)
            await session.execute(
                text(
                    "ALTER TABLE tool_call ADD CONSTRAINT tool_call_state_check "
                    "CHECK (state ? 'schema_version' "
                    "AND state->>'schema_version' = '1')"
                )
            )
            await session.execute(
                text(
                    "ALTER TABLE tool_audit ADD CONSTRAINT tool_audit_record_check "
                    "CHECK (record->>'schema_version' = '1')"
                )
            )
        call = ToolCall(
            id=uuid4(),
            principal=Principal(
                owner_id=owner_id,
                session_id=None,
                mode="disabled",
                authenticated=False,
            ),
            trace=Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4()),
            tool_id="clock.clock.now",
            resource_id="clock",
            arguments_hash="a" * 64,
            definition_hash="b" * 64,
            policy_version=1,
            idempotency_key=uuid4(),
            request_hash="c" * 64,
            created_at=1.0,
            expires_at=2.0,
        )
        with pytest.raises(IntegrityError, match="tool_call_state_check"):
            async with sessions() as session, session.begin():
                await session.execute(
                    insert(tool_call).values(
                        id=call.id,
                        owner_id=owner_id,
                        idempotency_key=call.idempotency_key,
                        state=call.model_dump(mode="json"),
                    )
                )
        assert await apply_migrations(dsn, Path("migrations")) == [head_revision()]
        store = PostgresToolStore(sessions)
        audit = ToolAudit(
            event_id=uuid4(),
            call_id=call.id,
            trace=call.trace,
            owner_id=owner_id,
            actor_id=None,
            session_id=None,
            mode="disabled",
            tool_id=call.tool_id,
            resource_hash=None,
            arguments_hash=None,
            policy_version=1,
            event="proposed",
            code="allow",
            at=1.0,
        )
        created = await store.create(call, audit)
        assert created.schema_version == 2
        assert created.status == "ready"
        async with sessions() as session:
            names = set(
                (
                    await session.execute(
                        text(
                            "SELECT conname FROM pg_constraint "
                            "WHERE conrelid IN ('tool_call'::regclass, "
                            "'tool_audit'::regclass)"
                        )
                    )
                )
                .scalars()
                .all()
            )
        assert "tool_call_state_check" not in names
        assert "tool_audit_record_check" not in names
        assert {
            "tool_call_schema_version_check",
            "tool_audit_schema_version_check",
        } <= names
    finally:
        await engine.dispose()


async def exercise(dsn, mode):
    url = dsn
    await upgrade_to(url, "276e58f438f9")  # 0004_chat
    assert await apply_migrations(url, Path("migrations")) != []
    assert await apply_migrations(url, Path("migrations")) == []
    calls = []

    async def invoke(arguments, trace):
        calls.append(trace)
        await asyncio.sleep(0.03)
        return {"done": True}

    async def uncertain(arguments, trace):
        calls.append(trace)
        raise OSError("synthetic lost remote result")

    definition = ToolDefinition(
        tool_id="fixture",
        effect=Effect.DOCUMENT_WRITE,
        argument_type=Arguments,
        roles=frozenset({"owner"}),
        resources=frozenset({"doc-1"}),
        enabled=True,
    )

    # Isolate durable tool claims from auth storage. PGlite cannot run a second
    # connection's auth transaction inside an open tool transaction. Durable auth
    # behavior is exercised separately in test_auth_postgres.py.
    auth_store = MemoryNormalizedAuthStore()

    def application(sessions, adapter=invoke):
        app = create_app(origin=ORIGIN)
        auth = install_auth(
            app,
            AuthSettings(origin=ORIGIN, mode=mode, attempt_limit=200),
            auth_store,
        )
        install_tools(
            app,
            auth,
            PostgresToolStore(sessions),
            ToolRegistry([RegisteredTool(definition, adapter)]),
        )
        return app

    first_engine = create_engine(
        url, pool_size=4, pool_timeout=3.0, command_timeout=3.0
    )
    second_engine = create_engine(
        url, pool_size=4, pool_timeout=3.0, command_timeout=3.0
    )
    first_sessions = create_sessionmaker(first_engine)
    second_sessions = create_sessionmaker(second_engine)
    try:
        first_app, second_app = (
            application(first_sessions),
            application(second_sessions),
        )
        token = "synthetic-policy-postgres-token-for-tests-123456"
        await first_app.state.auth.bootstrap(token, time.time() + 600)
        async with (
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=first_app), base_url=ORIGIN
            ) as first,
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=second_app), base_url=ORIGIN
            ) as second,
        ):

            async def auth_post(path, body):
                return await first.post(
                    "/api/v1/auth/" + path, json=body, headers={"Origin": ORIGIN}
                )

            options = (await auth_post("setup-options", {"token": token})).json()
            assert (
                await auth_post(
                    "complete",
                    {"credential": Authenticator().respond(options, register=True)},
                )
            ).status_code == 200
            async with first_sessions() as session, session.begin():
                await session.execute(
                    insert(owner).values(id=auth_store.owner_id)
                )
            if mode == "disabled":
                first.cookies.clear()
            second.cookies.update(first.cookies)
            body = {
                "tool_id": "fixture",
                "arguments": {"resource_id": "doc-1", "value": "synthetic"},
            }

            async def post(client, path="", payload=None):
                return await client.post(
                    "/api/v1/tools/calls" + path,
                    json=payload or body,
                    headers={
                        "Origin": ORIGIN,
                        "X-CSRF-Token": client.cookies.get("__Host-pda-csrf", ""),
                        "Idempotency-Key": str(uuid4()),
                    },
                )

            proposal = (await post(first)).json()
            call_id = proposal["id"]
            assert proposal["schema_version"] == 2
            assert proposal["status"] == "ready"
            assert (await post(first, f"/{call_id}/approval")).status_code == 404
            results = await asyncio.gather(
                post(first, f"/{call_id}/execution", body),
                post(second, f"/{call_id}/execution", body),
            )
            assert sorted(result.status_code for result in results) == [200, 409]
            assert len(calls) == 1
            assert (await second.get(f"/api/v1/tools/calls/{call_id}")).json()[
                "status"
            ] == "succeeded"

            first_app.state.tools.registry = ToolRegistry(
                [RegisteredTool(definition, uncertain)]
            )
            unknown_id = (await post(first)).json()["id"]
            assert (await post(first, f"/{unknown_id}/execution", body)).json()[
                "status"
            ] == "unknown"
            assert len(calls) == 2
            restarted = application(second_sessions)
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=restarted),
                base_url=ORIGIN,
                cookies=first.cookies,
            ) as client:
                assert (await client.get(f"/api/v1/tools/calls/{unknown_id}")).json()[
                    "status"
                ] == "unknown"
                assert (
                    await post(client, f"/{unknown_id}/execution", body)
                ).status_code == 409
            assert len(calls) == 2
    finally:
        await first_engine.dispose()
        await second_engine.dispose()


async def _claim_legacy_owner(session, owner_id) -> None:
    # Migration 0046 aborts when an owner row exists while auth_state has no
    # owner_id. Record the pre-created owner in the legacy aggregate so the
    # test fixtures migrate like a database that initialized auth normally.
    await session.execute(
        text(
            "UPDATE auth_state SET state = "
            "state || jsonb_build_object('owner_id', CAST(:owner_id AS text))"
        ),
        {"owner_id": str(owner_id)},
    )


async def upgrade_to(url: str, revision: str) -> None:
    engine = create_engine(url, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        async with engine.connect() as connection:

            def upgrade(sync_connection) -> None:
                cfg = migration_config()
                cfg.attributes["connection"] = sync_connection
                command.upgrade(cfg, revision)

            await connection.run_sync(upgrade)
            await connection.commit()
    finally:
        await engine.dispose()


async def exercise_legacy_rows(dsn):
    url = dsn
    # Apply only through 0007 so the v1 rows exist before 0015 widens the checks.
    await upgrade_to(url, "24f991c5389c")  # 0007_tool_policy
    owner_id = uuid4()
    call_id = uuid4()
    idempotency_key = uuid4()
    waiting_id = uuid4()
    trace = {
        "correlation_id": str(uuid4()),
        "request_id": str(uuid4()),
        "job_id": str(uuid4()),
    }
    principal = {
        "owner_id": str(owner_id),
        "session_id": None,
        "mode": "disabled",
        "authenticated": False,
        "role": "owner",
        "source": "user",
    }
    base_state = {
        "schema_version": 1,
        "principal": principal,
        "trace": trace,
        "tool_id": "fixture",
        "resource_id": "doc-1",
        "arguments_hash": "a" * 64,
        "definition_hash": "b" * 64,
        "policy_version": 1,
        "request_hash": "c" * 64,
        "decision": "confirm",
        "created_at": 1.0,
        "expires_at": 2.0,
    }
    engine = create_engine(url, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
            await _claim_legacy_owner(session, owner_id)
            for identifier, key, status, approval in (
                (call_id, idempotency_key, "waiting_approval", True),
                (waiting_id, uuid4(), "succeeded", False),
            ):
                state = {
                    **base_state,
                    "id": str(identifier),
                    "idempotency_key": str(key),
                    "status": status,
                }
                if approval:
                    state["approval"] = {
                        "id": str(uuid4()),
                        "expires_at": 2.0,
                        "approved_at": 1.5,
                        "consumed_at": None,
                    }
                await session.execute(
                    insert(tool_call).values(
                        id=identifier,
                        owner_id=owner_id,
                        idempotency_key=key,
                        state=state,
                    )
                )
            await session.execute(
                insert(tool_audit).values(
                    event_id=uuid4(),
                    call_id=call_id,
                    owner_id=owner_id,
                    event="proposed",
                    record={
                        "schema_version": 1,
                        "event_id": str(uuid4()),
                        "call_id": str(call_id),
                        "trace": trace,
                        "owner_id": str(owner_id),
                        "actor_id": None,
                        "session_id": None,
                        "mode": "disabled",
                        "tool_id": "fixture",
                        "resource_hash": None,
                        "arguments_hash": None,
                        "policy_version": 1,
                        "event": "proposed",
                        "code": "confirm",
                        "at": 1.0,
                    },
                )
            )
    finally:
        await engine.dispose()
    assert await apply_migrations(url, Path("migrations")) != []
    engine = create_engine(url, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        store = PostgresToolStore(sessions)
        async with sessions() as session:
            assert (
                await session.execute(select(func.count()).select_from(tool_call))
            ).scalar_one() == 2
            assert (
                await session.execute(select(func.count()).select_from(tool_audit))
            ).scalar_one() == 1
        async with store.transaction(call_id, owner_id) as tx:
            legacy_call = tx.call
            assert legacy_call.schema_version == 1
            assert legacy_call.status == "waiting_approval"
            assert legacy_call.legacy_obsolete is True
            assert legacy_call.idempotency_key == idempotency_key
        async with store.transaction(waiting_id, owner_id) as tx:
            assert tx.call.status == "succeeded"
            assert tx.call.legacy_obsolete is False
        # New v2 records coexist with the preserved v1 rows.
        new_state = {
            **base_state,
            "schema_version": 2,
            "id": str(uuid4()),
            "idempotency_key": str(uuid4()),
            "decision": "allow",
            "status": "ready",
        }
        new_call = ToolCall.model_validate(new_state)
        audit = ToolAudit(
            event_id=uuid4(),
            call_id=new_call.id,
            trace=new_call.trace,
            owner_id=owner_id,
            actor_id=None,
            session_id=None,
            mode="disabled",
            tool_id="fixture",
            resource_hash=None,
            arguments_hash=None,
            policy_version=1,
            event="proposed",
            code="allow",
            at=1.0,
        )
        created = await store.create(new_call, audit)
        assert created.schema_version == 2
        assert created.status == "ready"
        async with sessions() as session:
            versions = (
                (
                    await session.execute(
                        select(tool_call.c.state["schema_version"].astext)
                    )
                )
                .scalars()
                .all()
            )
            assert sorted(versions) == ["1", "1", "2"]
            audit_versions = (
                (
                    await session.execute(
                        select(tool_audit.c.record["schema_version"].astext)
                    )
                )
                .scalars()
                .all()
            )
            assert sorted(audit_versions) == ["1", "2"]
            assert (
                await session.execute(select(func.count()).select_from(tool_call))
            ).scalar_one() == 3
    finally:
        await engine.dispose()
