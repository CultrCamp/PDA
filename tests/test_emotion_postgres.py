import asyncio
import json
import math
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, select, text

from pda_agent_runtime.specialist.adapters import EmotionEngineContextSource
from pda_agent_runtime.specialist.types import EmotionContextScope
from pda_agents import AgentRole
from pda_emotion import EmotionDelta, EmotionEngine, EmotionProposal
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.emotion import PostgresEmotionStore
from pda_persistence.realtime import read_owner_events
from pda_persistence.schema import (
    character_bundle,
    conversation,
    owner,
    persona,
)


def test_postgres_emotion_ownership_idempotency_and_restart(postgres_dsn: str) -> None:
    dsn = postgres_dsn
    asyncio.run(exercise(dsn))


def test_postgres_emotion_apply_publishes_safe_owner_event_once_with_trace(
    postgres_dsn: str,
) -> None:
    asyncio.run(exercise_owner_event(postgres_dsn))


def test_postgres_specialist_emotion_context_verifies_character_persona_binding(
    postgres_dsn: str,
) -> None:
    asyncio.run(exercise_specialist_binding(postgres_dsn))


async def exercise_specialist_binding(dsn: str) -> None:
    url = dsn
    assert await apply_migrations(url) != []
    owner_id, other_owner = uuid4(), uuid4()
    persona_a, persona_b, persona_other = uuid4(), uuid4(), uuid4()
    character_a, character_b = uuid4(), uuid4()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
    engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
            for persona_id, name in (
                (persona_a, "A"),
                (persona_b, "B"),
            ):
                await session.execute(
                    insert(persona).values(
                        id=persona_id,
                        owner_id=owner_id,
                        name=name,
                        core_version=1,
                    )
                )
            for character_id, persona_id in (
                (character_a, persona_a),
                (character_b, persona_b),
            ):
                await session.execute(
                    insert(character_bundle).values(
                        id=character_id,
                        owner_id=owner_id,
                        persona_id=persona_id,
                        name=f"char-{character_id.hex[:8]}",
                        model_id="synthetic-model",
                        rig_path="/models/synthetic/rig.json",
                    )
                )

        class _PgBindingResolver:
            async def persona_for_character(
                self, owner_value: UUID, character_id: UUID
            ) -> UUID | None:
                async with sessions() as session:
                    return await session.scalar(
                        select(character_bundle.c.persona_id)
                        .join(
                            persona,
                            persona.c.id == character_bundle.c.persona_id,
                        )
                        .where(
                            character_bundle.c.id == character_id,
                            character_bundle.c.owner_id == owner_value,
                            persona.c.owner_id == owner_value,
                        )
                    )

        store = PostgresEmotionStore(sessions, clock=lambda: now)
        source = EmotionEngineContextSource(
            EmotionEngine(store, clock=lambda: now),
            persona_binding=_PgBindingResolver(),
        )

        # A persona bound to another character is never injected.
        cross_character = await source.snapshot(
            EmotionContextScope(
                owner_id=owner_id,
                role=AgentRole.EMOTION,
                character_id=character_a,
                persona_id=persona_b,
            )
        )
        assert cross_character is None

        # A character from another owner cannot resolve the binding.
        wrong_owner = await source.snapshot(
            EmotionContextScope(
                owner_id=other_owner,
                role=AgentRole.EMOTION,
                character_id=character_a,
                persona_id=persona_a,
            )
        )
        assert wrong_owner is None

        # An unbound persona is rejected.
        unbound = await source.snapshot(
            EmotionContextScope(
                owner_id=owner_id,
                role=AgentRole.EMOTION,
                character_id=character_a,
                persona_id=persona_other,
            )
        )
        assert unbound is None

        matched = await source.snapshot(
            EmotionContextScope(
                owner_id=owner_id,
                role=AgentRole.EMOTION,
                character_id=character_a,
                persona_id=persona_a,
            )
        )
        assert matched is not None
        assert matched.character_id == character_a
        assert matched.persona_id == persona_a
    finally:
        await engine.dispose()


async def exercise_owner_event(dsn: str) -> None:
    url = dsn
    assert await apply_migrations(url) != []
    owner_id, persona_id = uuid4(), uuid4()
    now = datetime(2026, 12, 26, 10, 0, tzinfo=UTC)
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
            reason="synthetic-private-reason",
        )

        async def events():
            async with sessions() as session:
                return await read_owner_events(session, owner_id, 0, 10)

        # Temporary mode never emits a durable owner event.
        temporary = await first.apply(
            persona_id, uuid4(), proposal, temporary=True, now=now
        )
        assert temporary.applied is False
        assert temporary.reason == "temporary"
        assert await events() == []

        trace_id = uuid4()
        event_id = uuid4()
        applied = await first.apply(
            persona_id, event_id, proposal, trace_id=trace_id, now=now
        )
        assert applied.applied is True
        published = await events()
        assert len(published) == 1
        event = published[0]
        assert event.type == "emotion.updated"
        assert event.stream_id == owner_id
        assert event.trace_id == trace_id
        assert event.occurred_at == now
        assert event.seq == 1
        assert set(event.payload) == {
            "persona_id",
            "version",
            "updated_at",
            "emotion",
            "relationship",
            "expression",
        }
        assert event.payload["persona_id"] == str(persona_id)
        assert event.payload["version"] == applied.snapshot.version
        assert event.payload["updated_at"] == now.isoformat()
        assert event.payload["emotion"] == applied.snapshot.emotion.model_dump(
            mode="json"
        )
        assert event.payload["relationship"] == (
            applied.snapshot.relationship.model_dump(mode="json")
        )
        assert event.payload["expression"] == (
            applied.snapshot.expression.model_dump(mode="json")
        )
        serialized = json.dumps(event.payload)
        assert "synthetic-private-reason" not in serialized
        assert "expression_intensity" not in serialized

        # Duplicate and fenced (not_owner) attempts never emit.
        clock[0] = now + timedelta(seconds=1)
        duplicate = await first.apply(
            persona_id, event_id, proposal, trace_id=uuid4(), now=clock[0]
        )
        assert duplicate.applied is False
        assert duplicate.reason == "duplicate"
        blocked = await second.apply(
            persona_id, uuid4(), proposal, trace_id=uuid4(), now=clock[0]
        )
        assert blocked.applied is False
        assert blocked.reason == "not_owner"
        assert len(await events()) == 1

        # Lease expiry allows takeover; omitted trace_id generates a fresh one.
        clock[0] = now + timedelta(seconds=30)
        taken = await second.apply(persona_id, uuid4(), proposal, now=clock[0])
        assert taken.applied is True
        published = await events()
        assert len(published) == 2
        assert published[1].seq == 2
        assert isinstance(published[1].trace_id, UUID)
        assert published[1].trace_id != UUID(int=0)
        assert published[1].trace_id != trace_id
        assert published[1].occurred_at == clock[0]
    finally:
        await engine.dispose()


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
        for bad in (math.nan, math.inf, -math.inf):
            with pytest.raises(ValueError, match="finite"):
                await store.set_expression_intensity(owner_id, bad)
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
        for raw_value in ("1e400", "-1e400"):
            async with sessions() as session, session.begin():
                await session.execute(
                    text(
                        "UPDATE settings SET value = CAST(:raw AS jsonb) "
                        "WHERE scope = 'owner' AND key = 'expression_intensity'"
                    ),
                    {"raw": f'{{"value": {raw_value}}}'},
                )
            assert await restarted.get_expression_intensity(owner_id) == 0.7
    finally:
        await engine.dispose()
