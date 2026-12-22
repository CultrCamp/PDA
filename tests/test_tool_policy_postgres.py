import asyncio
import json
import os
import time
from pathlib import Path
from uuid import uuid4

import asyncpg
import httpx2
import pytest

from pda_api.auth import AuthSettings, install_auth
from pda_api.main import create_app
from pda_api.tools import install_tools
from pda_persistence.auth import PostgresAuthStore
from pda_persistence.migrations import apply_migrations
from pda_persistence.tools import PostgresToolStore
from pda_security.tools import (
    Effect,
    RegisteredTool,
    ToolAudit,
    ToolCall,
    ToolDefinition,
    ToolRegistry,
)
from test_auth import ORIGIN, Authenticator
from test_tool_policy import Arguments


@pytest.mark.parametrize("mode", ["enforce", "disabled"])
def test_postgres_execution_claims_once_across_api_instances_and_restart(
    tmp_path, mode
):
    dsn = os.environ.get("PDA_TEST_POSTGRES")
    if not dsn:
        pytest.skip("Set PDA_TEST_POSTGRES to an isolated test service")
    asyncio.run(exercise(dsn, tmp_path, mode))


def test_postgres_v1_tool_records_coexist_with_v2_after_migration_0015():
    dsn = os.environ.get("PDA_TEST_POSTGRES")
    if not dsn:
        pytest.skip("Set PDA_TEST_POSTGRES to an isolated test service")
    asyncio.run(exercise_legacy_rows(dsn))


async def exercise(dsn, directory, mode):
    database = f"pda_test_{uuid4().hex}"
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f"CREATE DATABASE {database}")
        url = str(httpx2.URL(dsn).copy_with(path=f"/{database}"))
        legacy = directory / "v4"
        legacy.mkdir()
        for path in sorted(Path("migrations").glob("*.sql"))[:4]:
            (legacy / path.name).write_bytes(path.read_bytes())
        assert await apply_migrations(url, legacy) == [1, 2, 3, 4]
        assert await apply_migrations(url, Path("migrations")) == [
            5,
            6,
            7,
            8,
            9,
            10,
            11,
            12,
            13,
            14,
            15,
        ]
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

        def application(pool, adapter=invoke):
            app = create_app(origin=ORIGIN)
            auth = install_auth(
                app,
                AuthSettings(origin=ORIGIN, mode=mode, attempt_limit=200),
                PostgresAuthStore(pool),
            )
            install_tools(
                app,
                auth,
                PostgresToolStore(pool),
                ToolRegistry([RegisteredTool(definition, adapter)]),
            )
            return app

        async with (
            asyncpg.create_pool(
                url, min_size=1, max_size=4, command_timeout=3
            ) as first_pool,
            asyncpg.create_pool(
                url, min_size=1, max_size=4, command_timeout=3
            ) as second_pool,
        ):
            first_app, second_app = application(first_pool), application(second_pool)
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
                restarted = application(second_pool)
                async with httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=restarted),
                    base_url=ORIGIN,
                    cookies=first.cookies,
                ) as client:
                    assert (
                        await client.get(f"/api/v1/tools/calls/{unknown_id}")
                    ).json()["status"] == "unknown"
                    assert (
                        await post(client, f"/{unknown_id}/execution", body)
                    ).status_code == 409
                assert len(calls) == 2
    finally:
        await admin.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
        await admin.close()


async def exercise_legacy_rows(dsn):
    database = f"pda_test_{uuid4().hex}"
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f"CREATE DATABASE {database}")
        url = str(httpx2.URL(dsn).copy_with(path=f"/{database}"))
        # Apply only through 0007 so the v1 rows exist before 0015 widens the checks.
        legacy = Path("migrations")
        v7 = legacy.parent / f".tmp_migrations_{uuid4().hex}"
        v7.mkdir()
        try:
            for path in sorted(legacy.glob("*.sql"))[:7]:
                (v7 / path.name).write_bytes(path.read_bytes())
            assert await apply_migrations(url, v7) == [1, 2, 3, 4, 5, 6, 7]
        finally:
            for child in v7.iterdir():
                child.unlink()
            v7.rmdir()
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
        async with asyncpg.create_pool(url, min_size=1, max_size=2) as pool:
            await pool.execute("INSERT INTO owner(id) VALUES($1)", owner_id)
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
                await pool.execute(
                    "INSERT INTO tool_call(id,owner_id,idempotency_key,state) VALUES($1,$2,$3,$4::jsonb)",
                    identifier,
                    owner_id,
                    key,
                    json.dumps(state),
                )
            await pool.execute(
                "INSERT INTO tool_audit(event_id,call_id,owner_id,event,record) VALUES($1,$2,$3,$4,$5::jsonb)",
                uuid4(),
                call_id,
                owner_id,
                "proposed",
                json.dumps(
                    {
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
                    }
                ),
            )
        assert await apply_migrations(url, Path("migrations")) == list(range(8, 16))
        async with asyncpg.create_pool(url, min_size=1, max_size=2) as pool:
            store = PostgresToolStore(pool)
            async with pool.acquire() as connection:
                assert await connection.fetchval("SELECT count(*) FROM tool_call") == 2
                assert await connection.fetchval("SELECT count(*) FROM tool_audit") == 1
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
            async with pool.acquire() as connection:
                versions = await connection.fetch(
                    "SELECT state->>'schema_version' AS version FROM tool_call ORDER BY version"
                )
                assert sorted(row["version"] for row in versions) == ["1", "1", "2"]
                audit_versions = await connection.fetch(
                    "SELECT record->>'schema_version' AS version FROM tool_audit"
                )
                assert sorted(row["version"] for row in audit_versions) == ["1", "2"]
                assert await connection.fetchval("SELECT count(*) FROM tool_call") == 3
    finally:
        await admin.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
        await admin.close()
