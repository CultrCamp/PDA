import asyncio
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import asyncpg
import httpx2
import pytest

from pda_emotion import EmotionDelta, EmotionEngine, EmotionProposal
from pda_persistence.emotion import PostgresEmotionStore
from pda_persistence.migrations import apply_migrations

MIGRATIONS_DIR = Path("migrations")


def test_postgres_emotion_ownership_idempotency_and_restart() -> None:
    dsn = os.environ.get("PDA_TEST_POSTGRES")
    if not dsn:
        pytest.skip("Set PDA_TEST_POSTGRES to a dedicated test service")
    asyncio.run(exercise(dsn))


async def exercise(dsn: str) -> None:
    database = f"pda_emotion_test_{uuid4().hex}"
    admin = await asyncpg.connect(dsn)
    try:
        await admin.execute(f"CREATE DATABASE {database}")
        url = str(httpx2.URL(dsn).copy_with(path=f"/{database}"))
        assert await apply_migrations(url, MIGRATIONS_DIR) == list(range(1, 13))

        owner_id, persona_id = uuid4(), uuid4()
        now = datetime(2026, 12, 22, tzinfo=UTC)
        clock = [now]
        async with asyncpg.create_pool(url, min_size=1, max_size=4) as pool:
            await pool.execute(
                "INSERT INTO owner (id) VALUES ($1)", owner_id
            )
            await pool.execute(
                "INSERT INTO persona (id, owner_id, name, core_version) VALUES ($1, $2, 'Main', 1)",
                persona_id,
                owner_id,
            )
            await pool.execute(
                "INSERT INTO conversation (id, owner_id, persona_id) VALUES ($1, $2, $3)",
                uuid4(),
                owner_id,
                persona_id,
            )
            store = PostgresEmotionStore(pool, clock=lambda: clock[0])
            first = EmotionEngine(store, instance_id=uuid4(), clock=lambda: clock[0])
            second = EmotionEngine(store, instance_id=uuid4(), clock=lambda: clock[0])
            proposal = EmotionProposal(
                delta=EmotionDelta(valence=0.25, affection=0.03),
                reason="synthetic-positive",
            )

            event_id = uuid4()
            applied = await first.apply(persona_id, event_id, proposal, now=now)
            assert applied.applied is True
            assert applied.snapshot.emotion.valence == pytest.approx(0.25)
            assert applied.snapshot.relationship.affection == pytest.approx(0.43)

            # Another live engine is fenced while the first owner lease is valid.
            clock[0] = now + timedelta(seconds=1)
            blocked = await second.apply(persona_id, uuid4(), proposal, now=clock[0])
            assert blocked.applied is False
            assert blocked.reason == "not_owner"

            # Replaying the same event ID applies once.
            duplicate = await first.apply(persona_id, event_id, proposal, now=clock[0])
            assert duplicate.applied is False
            assert duplicate.reason == "duplicate"

            # Lease expiry lets a restarted engine take over from persisted state.
            clock[0] = now + timedelta(seconds=30)
            taken = await second.apply(persona_id, uuid4(), proposal, now=clock[0])
            assert taken.applied is True
            assert taken.snapshot.emotion.valence == pytest.approx(0.5, abs=1e-3)

            assert await store.get_expression_intensity(owner_id) == 0.7
            assert await store.set_expression_intensity(owner_id, 0.4) == 0.4
            assert await store.get_expression_intensity(owner_id) == 0.4

            snapshot = await store.snapshot_for_owner(owner_id)
            assert snapshot.persona_id == persona_id
            assert snapshot.emotion.valence == pytest.approx(0.5, abs=1e-3)
            history = await store.history_for_owner(owner_id)
            assert [record.owner_epoch for record in history] == [2, 1]

        # A brand-new pool/store restores the same persisted state.
        async with asyncpg.create_pool(url, min_size=1, max_size=2) as pool:
            restarted = PostgresEmotionStore(pool, clock=lambda: clock[0])
            restored = await restarted.snapshot_for_owner(owner_id)
            assert restored.emotion.valence == pytest.approx(0.5, abs=1e-3)
            assert await restarted.get_expression_intensity(owner_id) == 0.4
    finally:
        await admin.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
        await admin.close()
