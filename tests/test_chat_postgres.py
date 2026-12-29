import asyncio
import os
import sys
from base64 import b64encode
from datetime import UTC, datetime
from pathlib import Path
from secrets import token_bytes
from uuid import uuid4

import httpx2
import pytest
from alembic import command
from sqlalchemy import delete, func, select, text, update

from chat_fixture import fixture_app, seed, worker
from pda_persistence.alembic_runner import (
    apply_migrations,
    head_revision,
    migration_config,
)
from pda_persistence.chat import ChatConflict
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.postgres import PostgresChat
from pda_persistence.resources import open_chat
from pda_persistence.schema import (
    chat_job,
    chat_submission,
    message,
    owner,
    worker_heartbeat,
)
from pda_persistence.settings import ChatCipher, ChatSettings

ORIGIN = "http://testserver"
PASSWORD = "synthetic-owner"
MIGRATIONS_DIR = Path("migrations")


def test_two_clients_share_one_active_conversation_after_worker_restart(
    tmp_path: Path, fake_redis_url: str, postgres_dsn: str
) -> None:
    dsn = postgres_dsn
    asyncio.run(exercise_chat(tmp_path, dsn, fake_redis_url))


async def exercise_chat(tmp_path: Path, dsn: str, redis_url: str) -> None:
    settings = ChatSettings(
        schema_version=1,
        owner_id=uuid4(),
        postgres_ref=tmp_path / "postgres",
        redis_ref=tmp_path / "redis",
        chat_keys_ref=tmp_path / "keys.json",
        active_key_version=1,
        gateway_slot_directory=tmp_path / "worker-slot",
    )
    url = dsn
    database_dsn = str(url)
    settings.postgres_ref.write_text(database_dsn)
    settings.redis_ref.write_text(redis_url)
    key = b64encode(token_bytes(32)).decode()
    settings.chat_keys_ref.write_text(f'{{"1":"{key}"}}')
    settings_path = tmp_path / "chat.json"
    settings_path.write_text(settings.model_dump_json())

    # Verify a partial schema fails the guard and forward migration completes it.
    engine = create_engine(
        database_dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0
    )
    try:
        async with engine.connect() as connection:

            def upgrade(sync_connection) -> None:
                cfg = migration_config(MIGRATIONS_DIR)
                cfg.attributes["connection"] = sync_connection
                command.upgrade(cfg, "8c3ee6655ddc")

            await connection.run_sync(upgrade)
            await connection.commit()
        async with engine.connect() as connection:
            extension = (
                await connection.execute(
                    text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
                )
            ).scalar_one_or_none()
        assert extension == "vector"
    finally:
        await engine.dispose()

    with pytest.raises(RuntimeError, match="Unsupported primary chat schema"):
        async with open_chat(settings):
            pass

    assert await apply_migrations(database_dsn, MIGRATIONS_DIR) == [head_revision()]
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

        one, two = (
            worker(store, settings, request_timeout_seconds=10.0),
            worker(store, settings, request_timeout_seconds=10.0),
        )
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
            len((await pc.get(f"/api/v1/messages?after={cursor}")).json()["items"]) == 2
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
            env={**os.environ, "PDA_CONFIG_FILE": str(settings_path)},
        )
        try:
            await wait_for_event(pc, abandoned, "chat.delta")
        finally:
            if process.returncode is None:
                process.kill()
            await process.wait()

        # Expire the killed worker's heartbeat so recovery proves readiness restoration.
        engine = create_engine(
            database_dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            async with sessions() as session, session.begin():
                killed_worker_id = (
                    await session.execute(
                        select(worker_heartbeat.c.instance_id).where(
                            worker_heartbeat.c.role == "agent"
                        )
                    )
                ).scalar_one_or_none()
                await session.execute(
                    update(worker_heartbeat)
                    .where(worker_heartbeat.c.role == "agent")
                    .values(
                        observed_at=text("clock_timestamp() - interval '20 seconds'")
                    )
                )
        finally:
            await engine.dispose()

        stale_ready = await anonymous.get("/health/ready")
        assert stale_ready.status_code == 503
        assert stale_ready.json()["worker"] == "stale"

        later = (await send(mobile, "after worker restart")).json()["id"]
        replacement = worker(store, settings)
        async with asyncio.timeout(12):
            while not await replacement.tick():
                await asyncio.sleep(0.1)

        engine = create_engine(
            database_dsn, pool_size=1, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(engine)
        try:
            async with sessions() as session:
                recovered_worker_id = (
                    await session.execute(
                        select(worker_heartbeat.c.instance_id).where(
                            worker_heartbeat.c.role == "agent"
                        )
                    )
                ).scalar_one_or_none()
        finally:
            await engine.dispose()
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
        assert diag_body["worker"]["readiness_state"] == "ready"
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
            message["turn_id"] for message in items if message["role"] == "assistant"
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


def test_postgres_chat_submission_receipt_survives_conversation_delete(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_submission_receipt(postgres_dsn))


def test_legacy_chat_job_tombstone_blocks_resurrection_after_conversation_delete(
    postgres_dsn: str,
) -> None:
    asyncio.run(
        _exercise_legacy_chat_job_tombstone(postgres_dsn, backfill_receipt=False)
    )


def test_backfilled_legacy_receipt_replays_and_blocks_resurrection(
    postgres_dsn: str,
) -> None:
    asyncio.run(
        _exercise_legacy_chat_job_tombstone(postgres_dsn, backfill_receipt=True)
    )


async def _exercise_legacy_chat_job_tombstone(
    dsn: str, *, backfill_receipt: bool
) -> None:
    assert await apply_migrations(dsn, MIGRATIONS_DIR) == [head_revision()]
    owner_id = uuid4()
    cipher = ChatCipher({1: b"x" * 32}, 1)
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(owner.insert().values(id=owner_id))
        chat = PostgresChat(sessions, cipher)
        conversation = await chat.ensure_owner_conversation(owner_id)

        legacy_key = uuid4()
        legacy_turn_id = uuid4()
        legacy_text = "synthetic legacy turn"
        async with sessions() as session, session.begin():
            await session.execute(
                chat_job.insert().values(
                    id=legacy_turn_id,
                    conversation_id=conversation.id,
                    input_sequence=1,
                    idempotency_key=legacy_key,
                    trace_id=uuid4(),
                    state="cancelled",
                    checkpoint="terminal",
                )
            )
            message_id = uuid4()
            content, key_version = cipher.encrypt(legacy_text, message_id.bytes)
            await session.execute(
                message.insert().values(
                    id=message_id,
                    conversation_id=conversation.id,
                    turn_id=legacy_turn_id,
                    sequence=1,
                    role="user",
                    content_cipher=content,
                    key_version=key_version,
                )
            )
            if backfill_receipt:
                # Simulate a receipt backfilled by migration 0036/0042 for a
                # pre-0036 legacy chat_job: empty request_hash sentinel.
                await session.execute(
                    chat_submission.insert().values(
                        owner_id=owner_id,
                        idempotency_key=legacy_key,
                        conversation_id=conversation.id,
                        turn_id=legacy_turn_id,
                        request_hash=b"",
                    )
                )
        if backfill_receipt:
            replay = await chat.submit(owner_id, legacy_key, legacy_text, uuid4())
            assert replay.id == legacy_turn_id
            with pytest.raises(ChatConflict):
                await chat.submit(owner_id, legacy_key, "changed legacy", uuid4())

        await chat.delete_conversation(owner_id, conversation.id, datetime.now(UTC))
        with pytest.raises(ChatConflict):
            await chat.submit(owner_id, legacy_key, legacy_text, uuid4())
        async with sessions() as session:
            jobs = (
                await session.execute(
                    select(func.count())
                    .select_from(chat_job)
                    .where(chat_job.c.idempotency_key == legacy_key)
                )
            ).scalar_one()
            receipt = (
                (
                    await session.execute(
                        select(chat_submission).where(
                            chat_submission.c.owner_id == owner_id,
                            chat_submission.c.idempotency_key == legacy_key,
                        )
                    )
                )
                .mappings()
                .one()
            )
        assert jobs == 0
        assert bytes(receipt["request_hash"]) == b""
        assert receipt["conversation_id"] is None
        assert receipt["turn_id"] is None
    finally:
        await engine.dispose()


async def _exercise_submission_receipt(dsn: str) -> None:
    assert await apply_migrations(dsn, MIGRATIONS_DIR) == [head_revision()]
    owner_id = uuid4()
    cipher = ChatCipher({1: b"x" * 32}, 1)
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(owner.insert().values(id=owner_id))
        chat = PostgresChat(sessions, cipher)
        conversation = await chat.ensure_owner_conversation(owner_id)

        key = uuid4()
        turn = await chat.submit(owner_id, key, "synthetic receipt", uuid4())
        assert await chat.turn_start_cursor(owner_id, turn.id) == 0
        assert await chat.turn_start_cursor(owner_id, uuid4()) == 0
        first_events = await chat.events(
            owner_id, await chat.turn_start_cursor(owner_id, turn.id), 10
        )
        assert first_events[0].seq == 1
        assert first_events[0].stream_id == turn.id
        replay = await chat.submit(owner_id, key, "synthetic receipt", uuid4())
        assert replay.id == turn.id
        with pytest.raises(ChatConflict):
            await chat.submit(owner_id, key, "changed receipt", uuid4())

        # Legacy jobs without a receipt still replay through the owner-scoped
        # chat_job fallback.
        legacy_key = uuid4()
        legacy_turn = await chat.submit(
            owner_id, legacy_key, "synthetic legacy", uuid4()
        )
        assert await chat.turn_start_cursor(owner_id, legacy_turn.id) == 1
        async with sessions() as session, session.begin():
            await session.execute(
                delete(chat_submission).where(
                    chat_submission.c.owner_id == owner_id,
                    chat_submission.c.idempotency_key == legacy_key,
                )
            )
        legacy_replay = await chat.submit(
            owner_id, legacy_key, "synthetic legacy", uuid4()
        )
        assert legacy_replay.id == legacy_turn.id
        await chat.cancel(owner_id, legacy_turn.id)

        cancelled = await chat.cancel(owner_id, turn.id)
        assert cancelled.state == "cancelled"
        await chat.delete_conversation(owner_id, conversation.id, datetime.now(UTC))
        async with sessions() as session:
            receipt = (
                (
                    await session.execute(
                        select(chat_submission).where(
                            chat_submission.c.owner_id == owner_id,
                            chat_submission.c.idempotency_key == key,
                        )
                    )
                )
                .mappings()
                .one()
            )
        assert bytes(receipt["request_hash"]) == b""
        assert receipt["conversation_id"] is None
        assert receipt["turn_id"] is None
        with pytest.raises(ChatConflict):
            await chat.submit(owner_id, key, "synthetic receipt", uuid4())
        async with sessions() as session:
            remaining = (
                await session.execute(
                    select(func.count())
                    .select_from(chat_job)
                    .where(chat_job.c.idempotency_key == key)
                )
            ).scalar_one()
        assert remaining == 0
        replacement = await chat.active(owner_id)
        assert replacement.id != conversation.id
    finally:
        await engine.dispose()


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
