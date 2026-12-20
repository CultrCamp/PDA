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
from pda_persistence.resources import open_chat
from pda_persistence.settings import ChatSettings

ORIGIN = "http://testserver"
PASSWORD = "synthetic-owner"
MIGRATION = Path("migrations/0001_chat.sql")


def test_two_clients_share_one_active_conversation_after_worker_restart(
    tmp_path: Path,
) -> None:
    dsn = os.environ.get("PDA_TEST_POSTGRES")
    if not dsn:
        pytest.skip("Set PDA_TEST_POSTGRES to the dedicated pgvector test service")
    asyncio.run(exercise_chat(tmp_path, dsn))


async def exercise_chat(tmp_path: Path, dsn: str) -> None:
    database = f"pda_test_{uuid4().hex}"
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f"CREATE DATABASE {database}")
        connection = await asyncpg.connect(dsn, database=database)
        try:
            await connection.execute(MIGRATION.read_text(encoding="utf-8"))
        finally:
            await connection.close()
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
        settings.postgres_ref.write_text(str(url))
        settings.redis_ref.write_text(
            os.environ.get("PDA_TEST_REDIS", "redis://127.0.0.1:6379")
        )
        key = b64encode(token_bytes(32)).decode()
        settings.chat_keys_ref.write_text(f'{{"1":"{key}"}}')
        settings_path = tmp_path / "chat.json"
        settings_path.write_text(settings.model_dump_json())
        await seed(settings)

        api = fixture_app(settings, PASSWORD, ORIGIN)
        transport = httpx2.ASGITransport(app=api)
        async with (
            api.router.lifespan_context(api),
            httpx2.AsyncClient(
                transport=transport, base_url=ORIGIN, auth=("fixture", PASSWORD)
            ) as pc,
            httpx2.AsyncClient(
                transport=transport, base_url=ORIGIN, auth=("fixture", PASSWORD)
            ) as mobile,
            open_chat(settings) as (store, _),
        ):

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

            later = (await send(mobile, "after worker restart")).json()["id"]
            replacement = worker(store, settings)
            async with asyncio.timeout(12):
                while not await replacement.tick():
                    await asyncio.sleep(0.1)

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
