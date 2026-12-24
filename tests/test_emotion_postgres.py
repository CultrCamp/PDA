import asyncio
import math
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import insert

from pda_emotion import EmotionDelta, EmotionEngine, EmotionProposal
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.emotion import PostgresEmotionStore
from pda_persistence.schema import conversation, owner, persona


def test_postgres_emotion_ownership_idempotency_and_restart(postgres_dsn: str) -> None:
    dsn = postgres_dsn
    asyncio.run(exercise(dsn))


async def exercise(dsn: str) -> None:
    url = dsn
    assert await apply_migrations(url) != []

    owner_id, persona_id = uuid4(), uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    clock = [now]
    engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
            await session.execute(
                insert(persona).values(
                    id=persona_id, owner_id=owner_id, name="Main", core_version=1
                )
            )
            await session.execute(
                insert(conversation).values(
                    id=uuid4(), owner_id=owner_id, persona_id=persona_id
                )
            )
        store = PostgresEmotionStore(sessions, clock=lambda: clock[0])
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
        expected_valence = 0.25 * math.exp(-30 / 1800) + 0.25
        assert taken.snapshot.emotion.valence == pytest.approx(expected_valence)

        assert await store.get_expression_intensity(owner_id) == 0.7
        assert await store.set_expression_intensity(owner_id, 0.4) == 0.4
        assert await store.get_expression_intensity(owner_id) == 0.4

        snapshot = await store.snapshot_for_owner(owner_id)
        assert snapshot.persona_id == persona_id
        assert snapshot.emotion.valence == pytest.approx(expected_valence)
        history = await store.history_for_owner(owner_id)
        assert [record.owner_epoch for record in history] == [2, 1]
    finally:
        await engine.dispose()

    # A brand-new engine/store restores the same persisted state.
    engine = create_engine(url, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        restarted = PostgresEmotionStore(sessions, clock=lambda: clock[0])
        restored = await restarted.snapshot_for_owner(owner_id)
        assert restored.emotion.valence == pytest.approx(expected_valence)
        assert await restarted.get_expression_intensity(owner_id) == 0.4
    finally:
        await engine.dispose()
