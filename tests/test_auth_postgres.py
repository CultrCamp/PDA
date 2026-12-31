import asyncio
import time
from pathlib import Path

import httpx2
import pytest
from alembic import command

from pda_api.auth import AuthSettings, install_auth
from pda_api.auth_process import ProcessSettings, bootstrap
from pda_api.main import create_app
from pda_persistence.alembic_runner import (
    apply_migrations,
    head_revision,
    migration_config,
)
from pda_persistence.auth_store import PostgresNormalizedAuthStore
from pda_persistence.db import create_engine, create_sessionmaker
from test_auth import ORIGIN, Authenticator


def test_postgres_setup_and_recovery_are_atomic_across_connections(
    tmp_path, postgres_dsn: str, capsys: pytest.CaptureFixture[str]
):
    dsn = postgres_dsn
    asyncio.run(exercise(dsn, tmp_path, capsys))


async def exercise(dsn, directory, capsys: pytest.CaptureFixture[str]):
    url = dsn
    # Upgrade to an earlier revision, then continue to head.
    engine = create_engine(url, pool_size=1, pool_timeout=3.0, command_timeout=3.0)
    try:
        async with engine.connect() as connection:

            def upgrade(sync_connection) -> None:
                cfg = migration_config()
                cfg.attributes["connection"] = sync_connection
                command.upgrade(cfg, "7bfa25c8f5ae")

            await connection.run_sync(upgrade)
            await connection.commit()
    finally:
        await engine.dispose()
    # apply_migrations reports the head revision once the remaining chain applies.
    assert await apply_migrations(url, Path("migrations")) == [head_revision()]
    assert await apply_migrations(url, Path("migrations")) == []
    engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        store = PostgresNormalizedAuthStore(sessions)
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
        await bootstrap(config)
        printed = capsys.readouterr().out
        token = next(
            (
                line.split("=", 1)[1]
                for line in printed.splitlines()
                if line.startswith("setup_token=")
            ),
            None,
        )
        assert token is not None
        assert len(token) >= 40
        assert not (directory / "token.local").exists()
        with pytest.raises(ValueError):
            await bootstrap(config)
        assert "setup_token=" not in capsys.readouterr().out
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
            # #461/#484: recovery revokes every existing credential and leaves
            # only the restricted recovery session in the same transaction.
            async with store.transaction() as tx:
                owner_record = await tx.devices.get_owner()
                assert owner_record is not None
                active_credentials = await tx.credentials.list_credentials(
                    owner_record.id, active_only=True
                )
                active_sessions = [
                    item
                    for item in await tx.sessions.list_sessions(owner_record.id)
                    if item.revoked_at is None
                ]
            assert active_credentials == []
            assert len(active_sessions) == 1
            assert active_sessions[0].recovery is True
            # A fresh service instance reads the same committed singleton.
            restarted = create_app(origin=ORIGIN)
            install_auth(
                restarted,
                service.settings,
                PostgresNormalizedAuthStore(sessions),
            )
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
        await engine.dispose()


def test_concurrent_requests_on_two_sessions_postgres(postgres_dsn: str):
    asyncio.run(_concurrent_two_sessions(postgres_dsn))


async def _concurrent_two_sessions(dsn: str) -> None:
    await apply_migrations(dsn)
    engine = create_engine(dsn, pool_size=4, pool_timeout=5.0, command_timeout=5.0)
    sessions = create_sessionmaker(engine)
    try:
        store = PostgresNormalizedAuthStore(sessions)
        app = create_app(origin=ORIGIN)
        install_auth(
            app,
            AuthSettings(
                origin=ORIGIN,
                attempt_limit=100,
                activity_write_interval_seconds=0,
            ),
            store,
        )
        token = "synthetic-postgres-concurrent-session-token-1234567890"
        await app.state.auth.bootstrap(token, time.time() + 600)
        device = Authenticator()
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

            options = await post(first, "setup-options", {"token": token})
            assert options.status_code == 200
            assert (
                await post(
                    first,
                    "complete",
                    {"credential": device.respond(options.json(), register=True)},
                )
            ).status_code == 200
            login = await post(second, "login-options")
            assert login.status_code == 200
            assert (
                await post(
                    second,
                    "complete",
                    {"credential": device.respond(login.json())},
                )
            ).status_code == 200
            results = await asyncio.gather(
                first.get("/api/v1/messages"),
                second.get("/api/v1/messages"),
            )
            assert [result.status_code for result in results] == [503, 503]
    finally:
        await engine.dispose()
