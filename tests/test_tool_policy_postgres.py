import asyncio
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
from pda_security.tools import Effect, RegisteredTool, ToolDefinition, ToolRegistry
from test_auth import ORIGIN, Authenticator
from test_tool_policy import Arguments


@pytest.mark.parametrize("mode", ["enforce", "disabled"])
def test_postgres_approval_consumes_once_across_api_instances_and_restart(
    tmp_path, mode
):
    dsn = os.environ.get("PDA_TEST_POSTGRES")
    if not dsn:
        pytest.skip("Set PDA_TEST_POSTGRES to an isolated test service")
    asyncio.run(exercise(dsn, tmp_path, mode))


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
            reviewed=True,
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
                approval_key=b"s" * 32,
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

                call_id = (await post(first)).json()["id"]
                grant = await post(first, f"/{call_id}/approval")
                assert grant.status_code == 200
                payload = {**body, "approval_token": grant.json()["approval_token"]}
                results = await asyncio.gather(
                    post(first, f"/{call_id}/execution", payload),
                    post(second, f"/{call_id}/execution", payload),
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
                unknown_token = (await post(first, f"/{unknown_id}/approval")).json()[
                    "approval_token"
                ]
                unknown_body = {**body, "approval_token": unknown_token}
                assert (
                    await post(first, f"/{unknown_id}/execution", unknown_body)
                ).json()["status"] == "unknown"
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
                        await post(client, f"/{unknown_id}/execution", unknown_body)
                    ).status_code == 409
                assert len(calls) == 2
    finally:
        await admin.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
        await admin.close()
