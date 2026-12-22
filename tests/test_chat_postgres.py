import asyncio
import os
import sys
from base64 import b64encode
from pathlib import Path
from secrets import token_bytes
from uuid import uuid4

import asyncpg
import httpx2
import pytest

from chat_fixture import fixture_app, seed, worker
from pda_persistence.migrations import apply_migrations
from pda_persistence.resources import open_chat
from pda_persistence.settings import ChatSettings

ORIGIN = "http://testserver"
PASSWORD = "synthetic-owner"
MIGRATIONS_DIR = Path("migrations")


def test_two_clients_share_one_active_conversation_after_worker_restart(
    tmp_path: Path,
) -> None:
    dsn = os.environ.get("PDA_TEST_POSTGRES")
    redis_url = os.environ.get("PDA_TEST_REDIS")
    if not dsn or not redis_url:
        pytest.skip(
            "Set both PDA_TEST_POSTGRES and PDA_TEST_REDIS to dedicated test services"
        )
    asyncio.run(exercise_chat(tmp_path, dsn, redis_url))


async def exercise_chat(tmp_path: Path, dsn: str, redis_url: str) -> None:
    database = f"pda_test_{uuid4().hex}"
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f"CREATE DATABASE {database}")
        settings = ChatSettings(
            schema_version=1,
            owner_id=uuid4(),
            postgres_ref=tmp_path / "postgres",
            redis_ref=tmp_path / "redis",
            chat_keys_ref=tmp_path / "keys.json",
            active_key_version=1,
            gateway_slot_directory=tmp_path / "worker-slot",
        )
        url = httpx2.URL(dsn).copy_with(path=f"/{database}")
        database_dsn = str(url)
        settings.postgres_ref.write_text(database_dsn)
        settings.redis_ref.write_text(redis_url)
        key = b64encode(token_bytes(32)).decode()
        settings.chat_keys_ref.write_text(f'{{"1":"{key}"}}')
        settings_path = tmp_path / "chat.json"
        settings_path.write_text(settings.model_dump_json())

        # Verify v1 fails schema guard and forward migration upgrades cleanly to v2.
        connection = await asyncpg.connect(database_dsn)
        try:
            await connection.execute(
                (MIGRATIONS_DIR / "0001_chat.sql").read_text(encoding="utf-8")
            )
            assert (
                await connection.fetchval(
                    "SELECT extname FROM pg_extension WHERE extname = 'vector'"
                )
                == "vector"
            )
        finally:
            await connection.close()

        with pytest.raises(RuntimeError, match="Unsupported primary chat schema"):
            async with open_chat(settings):
                pass

        assert await apply_migrations(database_dsn, MIGRATIONS_DIR) == [
            2,
            3,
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
        assert await apply_migrations(database_dsn, MIGRATIONS_DIR) == []
        await seed(settings, migrations_dir=MIGRATIONS_DIR)

        api = fixture_app(settings, PASSWORD, ORIGIN)
        transport = httpx2.ASGITransport(app=api)
        async with (
            api.router.lifespan_context(api),
            httpx2.AsyncClient(transport=transport, base_url=ORIGIN) as anonymous,
            httpx2.AsyncClient(
                transport=transport, base_url=ORIGIN, auth=("fixture", PASSWORD)
            ) as pc,
            httpx2.AsyncClient(
                transport=transport, base_url=ORIGIN, auth=("fixture", PASSWORD)
            ) as mobile,
            open_chat(settings) as (store, wakeup),
        ):
            assert await wakeup.reachable() is True
            await wakeup.signal()
            await asyncio.wait_for(wakeup.wait(), timeout=2)

            before_worker = await anonymous.get("/health/ready")
            assert before_worker.status_code == 503
            assert before_worker.json() == {
                "status": "not_ready",
                "mode": "degraded",
                "database": "ok",
                "worker": "missing",
            }
            assert (await anonymous.get("/api/v1/ops/diagnostics")).status_code == 401
            assert (await anonymous.get("/api/v1/ops/metrics")).status_code == 401

            async def send(
                client: httpx2.AsyncClient, message: str, key: str | None = None
            ):
                return await client.post(
                    "/api/v1/turns",
                    json={"text": message},
                    headers={"Origin": ORIGIN, "Idempotency-Key": key or str(uuid4())},
                )

            active = "/api/v1/conversations/active"
            left, right = await asyncio.gather(pc.get(active), mobile.get(active))
            assert left.status_code == right.status_code == 200
            conversation = left.json()["id"]
            assert conversation == right.json()["id"]
            key = str(uuid4())
            first, second, replay = await asyncio.gather(
                send(pc, "synthetic PC", key),
                send(mobile, "synthetic mobile"),
                send(mobile, "synthetic PC", key),
            )
            assert first.status_code == second.status_code == replay.status_code == 202
            assert first.json()["id"] == replay.json()["id"] != second.json()["id"]
            assert (await send(pc, "changed input", key)).status_code == 409
            assert (
                await pc.post(
                    "/api/v1/turns",
                    json={"text": "cross origin"},
                    headers={
                        "Origin": "http://other.test",
                        "Idempotency-Key": str(uuid4()),
                    },
                )
            ).status_code == 403

            one, two = worker(store, settings), worker(store, settings)
            assert sorted(await asyncio.gather(one.tick(), two.tick())) == [False, True]
            ready = await anonymous.get("/health/ready")
            assert ready.status_code == 200
            assert ready.json() == {
                "status": "ok",
                "mode": "normal",
                "database": "ok",
                "worker": "ready",
            }
            assert await two.tick()
            page = (await mobile.get("/api/v1/messages?limit=2")).json()
            assert len(page["items"]) == 2
            cursor = page["next_cursor"]
            assert (
                len((await pc.get(f"/api/v1/messages?after={cursor}")).json()["items"])
                == 2
            )

            failed = (await send(pc, "/fail")).json()["id"]
            assert await one.tick()
            slow = (await send(mobile, "/slow")).json()["id"]
            pending = asyncio.create_task(two.tick())
            await wait_for_event(pc, slow, "chat.delta")
            cancellation = f"/api/v1/turns/{slow}/cancellation"
            assert (
                await pc.put(cancellation, headers={"Origin": ORIGIN})
            ).status_code == 200
            assert await pending
            assert (await mobile.put(cancellation, headers={"Origin": ORIGIN})).json()[
                "state"
            ] == "cancelled"

            abandoned = (await send(pc, "/slow")).json()["id"]
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                str(Path("tests/chat_fixture.py").resolve()),
                env={**os.environ, "PDA_SMOKE_CONFIG": str(settings_path)},
            )
            try:
                await wait_for_event(pc, abandoned, "chat.delta")
            finally:
                if process.returncode is None:
                    process.kill()
                await process.wait()

            # Expire the killed worker's heartbeat so recovery proves readiness restoration.
            check_conn = await asyncpg.connect(database_dsn)
            try:
                killed_worker_id = await check_conn.fetchval(
                    "SELECT instance_id FROM worker_heartbeat WHERE role = 'agent'"
                )
                await check_conn.execute(
                    """UPDATE worker_heartbeat
                       SET observed_at = clock_timestamp() - interval '20 seconds'
                       WHERE role = 'agent'"""
                )
            finally:
                await check_conn.close()

            stale_ready = await anonymous.get("/health/ready")
            assert stale_ready.status_code == 503
            assert stale_ready.json()["worker"] == "stale"

            later = (await send(mobile, "after worker restart")).json()["id"]
            replacement = worker(store, settings)
            async with asyncio.timeout(12):
                while not await replacement.tick():
                    await asyncio.sleep(0.1)

            check_conn = await asyncpg.connect(database_dsn)
            try:
                recovered_worker_id = await check_conn.fetchval(
                    "SELECT instance_id FROM worker_heartbeat WHERE role = 'agent'"
                )
            finally:
                await check_conn.close()
            assert recovered_worker_id != killed_worker_id

            recovered_ready = await anonymous.get("/health/ready")
            assert recovered_ready.status_code == 200
            assert recovered_ready.json()["worker"] == "ready"
            diagnostics = await pc.get("/api/v1/ops/diagnostics")
            assert diagnostics.status_code == 200
            diag_body = diagnostics.json()
            assert diag_body["mode"] == "normal"
            assert diag_body["database"] == "ok"
            assert diag_body["redis_wakeup"] == "ok"
            assert diag_body["worker"]["status"] == "ready"
            assert diag_body["worker"]["ready"] is True
            assert diag_body["jobs"] == {
                "queued": 0,
                "running": 0,
                "succeeded": 3,
                "failed": 2,
                "cancelled": 1,
            }
            metrics = await pc.get("/api/v1/ops/metrics")
            assert metrics.status_code == 200
            assert "pda_worker_ready 1" in metrics.text
            assert "pda_redis_wakeup_reachable 1" in metrics.text
            assert 'pda_chat_jobs{state="succeeded"} 3' in metrics.text

            assert (await mobile.get(active)).json()["id"] == conversation
            items = (await pc.get("/api/v1/messages")).json()["items"]
            turns = {
                message["turn_id"]: message
                for message in items
                if message["role"] == "user"
            }
            assert turns[failed]["state"] == "failed"
            assert turns[slow]["state"] == "cancelled"
            assert turns[abandoned]["error_code"] == "worker_interrupted"
            assert turns[later]["state"] == "succeeded"
            assert not {failed, slow, abandoned} & {
                message["turn_id"]
                for message in items
                if message["role"] == "assistant"
            }
            assert [message["sequence"] for message in items] == list(
                range(1, len(items) + 1)
            )
            events = (await pc.get("/api/v1/events?limit=100")).json()["items"]
            assert [event["seq"] for event in events] == list(range(1, len(events) + 1))
            assert any(
                event["type"] == "chat.delta"
                for event in events
                if event["stream_id"] == failed
            )
            assert any(
                event["type"] == "chat.failed"
                for event in events
                if event["stream_id"] == failed
            )
            assert {event["schema_version"] for event in events} == {1}
            assert any(
                message["text"] == "모의 응답입니다. 메시지를 받았어요."
                for message in items
            )
    finally:
        await admin.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
        await admin.close()


async def wait_for_event(
    client: httpx2.AsyncClient, turn: str, event_type: str
) -> None:
    cursor = 0
    async with asyncio.timeout(6):
        while True:
            response = await client.get(f"/api/v1/events?after={cursor}")
            response.raise_for_status()
            for event in response.json()["items"]:
                cursor = event["seq"]
                if event["stream_id"] == turn and event["type"] == event_type:
                    return
            await asyncio.sleep(0.05)
