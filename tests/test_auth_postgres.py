import asyncio
import os
from pathlib import Path
from uuid import uuid4

import asyncpg
import httpx2
import pytest

from pda_api.auth import AuthSettings, install_auth
from pda_api.auth_process import ProcessSettings, bootstrap
from pda_api.main import create_app
from pda_persistence.auth import PostgresAuthStore
from pda_persistence.migrations import apply_migrations
from test_auth import ORIGIN, Authenticator


def test_postgres_setup_and_recovery_are_atomic_across_connections(tmp_path):
    dsn = os.environ.get("PDA_TEST_POSTGRES")
    if not dsn:
        pytest.skip("Set PDA_TEST_POSTGRES to an isolated test service")
    asyncio.run(exercise(dsn, tmp_path))


async def exercise(dsn, directory):
    database = f"pda_test_{uuid4().hex}"
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f"CREATE DATABASE {database}")
        url = str(httpx2.URL(dsn).copy_with(path=f"/{database}"))
        legacy = directory / "v3"
        legacy.mkdir()
        for name in ("0001_chat.sql", "0002_worker_heartbeat.sql", "0003_auth.sql"):
            (legacy / name).write_bytes((Path("migrations") / name).read_bytes())
        assert await apply_migrations(url, legacy) == [1, 2, 3]
        assert await apply_migrations(url, Path("migrations")) == [
            4,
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
        assert await apply_migrations(url, Path("migrations")) == []
        async with asyncpg.create_pool(
            url, min_size=2, max_size=4, command_timeout=3
        ) as pool:
            store = PostgresAuthStore(pool)
            app = create_app(origin=ORIGIN)
            service = install_auth(
                app, AuthSettings(origin=ORIGIN, attempt_limit=100), store
            )
            reference = directory / "postgres.local"
            reference.write_text(url)
            config = directory / "auth.local"
            config.write_text(
                ProcessSettings(origin=ORIGIN, postgres_ref=reference).model_dump_json()
            )
            output = directory / "token.local"
            await bootstrap(config, output)
            token = output.read_text()
            assert len(token) >= 40
            with pytest.raises(FileExistsError):
                await bootstrap(config, output)
            assert output.read_text() == token
            rejected = directory / "rejected.local"
            with pytest.raises(ValueError):
                await bootstrap(config, rejected)
            assert not rejected.exists()
            transport = httpx2.ASGITransport(app=app)
            async with (
                httpx2.AsyncClient(transport=transport, base_url=ORIGIN) as first,
                httpx2.AsyncClient(transport=transport, base_url=ORIGIN) as second,
            ):

                async def post(client, action, body=None):
                    return await client.post(
                        f"/api/v1/auth/{action}",
                        json=body or {},
                        headers={
                            "Origin": ORIGIN,
                            "X-CSRF-Token": client.cookies.get("__Host-pda-csrf", ""),
                        },
                    )

                options = await asyncio.gather(
                    post(first, "setup-options", {"token": token}),
                    post(second, "setup-options", {"token": token}),
                )
                results = await asyncio.gather(
                    *[
                        post(
                            client,
                            "complete",
                            {
                                "credential": Authenticator().respond(
                                    option.json(), register=True
                                )
                            },
                        )
                        for client, option in zip((first, second), options)
                    ]
                )
                assert sorted(result.status_code for result in results) == [200, 401]
                winner = first if results[0].status_code == 200 else second
                code = (await post(winner, "recovery-codes")).json()["codes"][0]
                recovery = await asyncio.gather(
                    post(first, "recover", {"code": code}),
                    post(second, "recover", {"code": code}),
                )
                assert sorted(result.status_code for result in recovery) == [200, 401]
                # A fresh service instance reads the same committed singleton.
                restarted = create_app(origin=ORIGIN)
                install_auth(restarted, service.settings, PostgresAuthStore(pool))
                async with httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=restarted), base_url=ORIGIN
                ) as client:
                    assert not (await client.get("/api/v1/auth/status")).json()[
                        "setup_pending"
                    ]
                    assert (
                        await client.post(
                            "/api/v1/auth/setup-options",
                            json={"token": token},
                            headers={"Origin": ORIGIN},
                        )
                    ).status_code == 404
    finally:
        await admin.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
        await admin.close()
