import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from sqlalchemy import insert, select

from pda_memory import (
    MemoryEngine,
    MemoryProposal,
    MemoryQuery,
    MemoryRevision,
    MemorySource,
)
from pda_memory.model import MemoryAccessScope
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.memory import PostgresMemoryStore
from pda_persistence.schema import (
    auth_audit,
    character_bundle,
    conversation,
    outbox,
    owner,
    persona,
    persona_traits,
)


def test_postgres_memory_round_trip_scope_merge_tombstone_export(
    postgres_dsn: str,
) -> None:
    dsn = postgres_dsn
    asyncio.run(exercise(dsn))


async def exercise(dsn: str) -> None:
    url = dsn
    assert await apply_migrations(url, Path("migrations")) != []
    owner_id, persona_id, character_id = uuid4(), uuid4(), uuid4()
    conversation_id, turn_id = uuid4(), uuid4()
    other_persona_id, other_character_id = uuid4(), uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    db_engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(db_engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
            await session.execute(
                insert(persona).values(
                    id=persona_id, owner_id=owner_id, name="Main", core_version=1
                )
            )
            await session.execute(
                insert(persona_traits).values(persona_id=persona_id, tone="concise")
            )
            await session.execute(
                insert(character_bundle).values(
                    id=character_id,
                    owner_id=owner_id,
                    persona_id=persona_id,
                    name="Main",
                    model_id="hanaka-haru",
                    rig_path="/models/hanaka-haru/rig.json",
                )
            )
            await session.execute(
                insert(conversation).values(
                    id=conversation_id,
                    owner_id=owner_id,
                    persona_id=persona_id,
                    character_id=character_id,
                )
            )
            await session.execute(
                insert(persona).values(
                    id=other_persona_id,
                    owner_id=owner_id,
                    name="Second",
                    core_version=1,
                )
            )
            await session.execute(
                insert(persona_traits).values(persona_id=other_persona_id, tone="calm")
            )
            await session.execute(
                insert(character_bundle).values(
                    id=other_character_id,
                    owner_id=owner_id,
                    persona_id=other_persona_id,
                    name="Second",
                    model_id="hanaka-haru",
                    rig_path="/models/hanaka-haru/rig.json",
                )
            )
        store = PostgresMemoryStore(sessions)
        engine = MemoryEngine(store, clock=lambda: now)
        source = MemorySource(
            source_kind="conversation",
            source_character_id=character_id,
            conversation_id=conversation_id,
            turn_id=turn_id,
            source_time=now,
            citation_label="synthetic",
        )
        shared = await engine.apply(
            owner_id,
            MemoryProposal(
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                origin_character_id=character_id,
                content="User prefers synthetic tea.",
                sources=(source,),
                fact_kind="explicit",
                confidence=0.9,
                importance=0.6,
                valid_from=now,
                valid_to=now + timedelta(hours=1),
            ),
            actor="memory_role",
            origin_character_id=character_id,
            origin_conversation_id=conversation_id,
            origin_turn_id=turn_id,
            now=now,
        )
        assert shared.applied and shared.memory is not None
        memory = shared.memory

        duplicate = await engine.apply(
            owner_id,
            MemoryProposal(
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                origin_character_id=character_id,
                content="  user prefers synthetic tea. ",
                sources=(source,),
                importance=0.9,
            ),
            actor="memory_role",
            origin_character_id=character_id,
            origin_conversation_id=conversation_id,
            origin_turn_id=turn_id,
            now=now,
        )
        assert duplicate.kind == "merged"
        assert duplicate.memory is not None
        assert duplicate.memory.id == memory.id
        assert duplicate.memory.version == 2

        character_memory = await engine.apply(
            owner_id,
            MemoryProposal(
                type="relational",
                area="self",
                scope_kind="character",
                character_id=character_id,
                origin_character_id=character_id,
                content="Character enjoys quiet evenings.",
                valid_from=now,
                valid_to=now + timedelta(hours=1),
                sources=(source,),
            ),
            actor="memory_role",
            origin_character_id=character_id,
            origin_conversation_id=conversation_id,
            origin_turn_id=turn_id,
            now=now,
        )
        assert character_memory.applied and character_memory.memory is not None

        other_memory = await engine.apply(
            owner_id,
            MemoryProposal(
                type="episodic",
                area="personal",
                scope_kind="character",
                character_id=other_character_id,
                content="Second character visited the synthetic park.",
                sources=(MemorySource(source_kind="manual"),),
            ),
            actor="user",
            now=now,
        )
        assert other_memory.applied and other_memory.memory is not None

        visible = await engine.search(
            owner_id, MemoryQuery(limit=20), allowed_character_id=character_id
        )
        assert {item.content for item in visible} == {
            "User prefers synthetic tea.",
            "Character enjoys quiet evenings.",
        }
        other = await engine.search(
            owner_id, MemoryQuery(limit=20), allowed_character_id=other_character_id
        )
        assert {item.content for item in other} == {
            "User prefers synthetic tea.",
            "Second character visited the synthetic park.",
        }
        assert (
            await engine.search(
                owner_id,
                MemoryQuery(limit=20, valid_at=now + timedelta(hours=2)),
                allowed_character_id=character_id,
            )
            == []
        )

        updated = await engine.apply(
            owner_id,
            MemoryProposal(
                op="update",
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                content="User prefers synthetic green tea.",
                sources=(source,),
                fact_kind="explicit",
                confidence=0.95,
                importance=0.8,
                existing_id=memory.id,
                expected_version=2,
                reason="refined",
            ),
            actor="user",
            now=now,
        )
        assert updated.applied and updated.memory is not None
        assert updated.memory.version == 3
        assert len(await engine.history(owner_id, memory.id)) == 3

        conflict = await engine.apply(
            owner_id,
            MemoryProposal(
                op="contradict",
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                content="User dislikes synthetic green tea.",
                sources=(source,),
                existing_id=memory.id,
                expected_version=3,
            ),
            actor="user",
            now=now,
        )
        assert conflict.applied and conflict.links
        assert len(await engine.links(owner_id, memory.id)) == 1

        pinned = await engine.apply(
            owner_id,
            MemoryProposal(
                op="pin",
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                pinned=True,
                existing_id=memory.id,
                expected_version=3,
            ),
            actor="user",
            now=now,
        )
        assert pinned.applied and pinned.memory is not None
        assert pinned.memory.pinned is True

        deleted = await engine.apply(
            owner_id,
            MemoryProposal(
                op="delete",
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                existing_id=memory.id,
                expected_version=4,
            ),
            actor="user",
            now=now,
        )
        assert deleted.applied and deleted.memory is not None
        assert deleted.memory.status == "deleted"
        tombstoned = await engine.apply(
            owner_id,
            MemoryProposal(
                op="update",
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                content="revive",
                sources=(source,),
                existing_id=memory.id,
                expected_version=5,
            ),
            actor="user",
            now=now,
        )
        assert tombstoned.applied is False
        assert tombstoned.reason == "tombstoned"

        tombstoned_recreate = await engine.apply(
            owner_id,
            MemoryProposal(
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                origin_character_id=character_id,
                content="  user prefers synthetic green tea. ",
                sources=(source,),
                fact_kind="explicit",
                confidence=0.9,
                importance=0.6,
            ),
            actor="memory_role",
            origin_character_id=character_id,
            origin_conversation_id=conversation_id,
            origin_turn_id=turn_id,
            now=now,
        )
        assert tombstoned_recreate.applied is False
        assert tombstoned_recreate.kind == "skipped"
        assert tombstoned_recreate.reason == "tombstoned"
        assert tombstoned_recreate.memory is not None
        assert tombstoned_recreate.memory.id == memory.id

        private = character_memory.memory
        private_deleted = await engine.apply(
            owner_id,
            MemoryProposal(
                op="delete",
                type=private.type,
                area=private.area,
                scope_kind="character",
                character_id=character_id,
                existing_id=private.id,
                expected_version=private.version,
            ),
            actor="user",
            now=now,
        )
        assert private_deleted.applied
        assert await engine.history(owner_id, private.id) == []
        private_revival = await engine.apply(
            owner_id,
            MemoryProposal(
                op="update",
                type=private.type,
                area=private.area,
                scope_kind="character",
                character_id=character_id,
                content="revive private memory",
                sources=(source,),
                existing_id=private.id,
                expected_version=2,
            ),
            actor="user",
            now=now,
        )
        assert private_revival.reason == "tombstoned"

        # The public store accepts retention deadlines, which proposals do not expose.
        # Persist one deadline in each scope and query through the engine across it.
        expiry = now + timedelta(hours=1)
        ttl_ids = set()
        for template in (memory, private):
            ttl_id, revision_id = uuid4(), uuid4()
            revision = MemoryRevision(
                id=revision_id,
                memory_id=ttl_id,
                content=f"TTL {template.scope_kind}",
                sources=(source,),
                fact_kind="explicit",
                confidence=0.9,
                valid_from=now,
                valid_to=expiry,
                actor="user",
                created_at=now,
            )
            await store.create(
                owner_id,
                template.model_copy(
                    update={
                        "id": ttl_id,
                        "current_revision_id": revision_id,
                        "content": revision.content,
                        "version": 1,
                        "expires_at": expiry,
                        "valid_from": now,
                        "valid_to": expiry,
                        "sources": (source,),
                    }
                ),
                revision,
                now=now,
            )
            ttl_ids.add(ttl_id)
        before_expiry = await engine.search(
            owner_id, MemoryQuery(limit=20), allowed_character_id=character_id, now=now
        )
        assert ttl_ids <= {item.id for item in before_expiry}
        after_expiry = await engine.search(
            owner_id,
            MemoryQuery(limit=20),
            allowed_character_id=character_id,
            now=expiry,
        )
        assert ttl_ids.isdisjoint(item.id for item in after_expiry)
        expired_visible = await engine.search(
            owner_id,
            MemoryQuery(limit=20, include_expired=True),
            allowed_character_id=character_id,
            now=expiry,
        )
        assert ttl_ids <= {item.id for item in expired_visible}

        exported = await engine.export(owner_id)
        assert {item.entity_id for item in exported.tombstones} == {
            memory.id,
            private.id,
        }
        assert all(
            item.propagation_state == "propagated" for item in exported.tombstones
        )
        assert len(exported.memories) == 6
        assert all(
            item.memory_id not in {memory.id, private.id} for item in exported.revisions
        )
        assert exported.links == ()
        for access in (
            MemoryAccessScope(character_id=character_id),
            MemoryAccessScope(character_id=None, scope_kind="owner_shared"),
            MemoryAccessScope(character_id=other_character_id, scope_kind="character"),
        ):
            scoped = await engine.export(owner_id, scope=access)
            expected_ids = {
                item.id for item in exported.memories if access.allows(item)
            }
            assert {item.id for item in scoped.memories} == expected_ids
            assert all(item.memory_id in expected_ids for item in scoped.revisions)
            assert all(item.entity_id in expected_ids for item in scoped.tombstones)
            assert all(
                item.from_memory_id in expected_ids
                and item.to_memory_id in expected_ids
                for item in scoped.links
            )
        async with sessions() as session:
            outbox_row = (
                (
                    await session.execute(
                        select(outbox.c.topic).where(outbox.c.entity_id == memory.id)
                    )
                )
                .mappings()
                .first()
            )
            assert outbox_row is not None
            assert outbox_row["topic"] == "memory.deleted"
    finally:
        await db_engine.dispose()

    db_engine = create_engine(url, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(db_engine)
    try:
        restarted = PostgresMemoryStore(sessions)
        record = await restarted.get(owner_id, memory.id)
        assert record is not None and record.status == "deleted"
        revisions = await restarted.revisions(owner_id, memory.id)
        assert revisions == []
        restarted_engine = MemoryEngine(restarted, clock=lambda: expiry)
        assert (await restarted_engine.get(owner_id, private.id)).status == "deleted"
        assert await restarted_engine.history(owner_id, private.id) == []
        restored_visible = await restarted_engine.search(
            owner_id, MemoryQuery(limit=20), allowed_character_id=character_id
        )
        assert {memory.id, private.id, *ttl_ids}.isdisjoint(
            item.id for item in restored_visible
        )
        second_visible = await restarted_engine.search(
            owner_id, MemoryQuery(limit=20), allowed_character_id=other_character_id
        )
        assert other_memory.memory.id in {item.id for item in second_visible}
    finally:
        await db_engine.dispose()


def test_postgres_personality_history_calibration_and_claim_expression(
    postgres_dsn: str,
) -> None:
    dsn = postgres_dsn
    asyncio.run(exercise_personality(dsn))


async def exercise_personality(dsn: str) -> None:
    url = dsn
    assert await apply_migrations(url, Path("migrations")) != []
    owner_id, persona_id, character_id = uuid4(), uuid4(), uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    db_engine = create_engine(url, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(db_engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
            await session.execute(
                insert(persona).values(
                    id=persona_id, owner_id=owner_id, name="Main", core_version=1
                )
            )
            await session.execute(
                insert(persona_traits).values(persona_id=persona_id, tone="concise")
            )
            await session.execute(
                insert(character_bundle).values(
                    id=character_id,
                    owner_id=owner_id,
                    persona_id=persona_id,
                    name="Main",
                    model_id="hanaka-haru",
                    rig_path="/models/hanaka-haru/rig.json",
                )
            )
            await session.execute(
                insert(conversation).values(
                    id=uuid4(),
                    owner_id=owner_id,
                    persona_id=persona_id,
                    character_id=character_id,
                )
            )
        from pda_emotion import EmotionEngine
        from pda_memory import (
            CalibrationService,
            NeutralCalibrationRequest,
            PersonalityEngine,
            PersonalityExperienceContext,
            PersonalityProposal,
            PersonalityTraits,
            RelationshipDelta,
            RelationshipExpression,
        )
        from pda_persistence.emotion import PostgresEmotionStore
        from pda_persistence.personality import PostgresPersonalityStore
        from pda_persistence.postgres import PostgresChat
        from pda_persistence.settings import ChatCipher

        cipher = ChatCipher({1: b"x" * 32}, 1)
        chat = PostgresChat(sessions, cipher)
        store = PostgresPersonalityStore(sessions, chat, clock=lambda: now)
        engine = PersonalityEngine(store, clock=lambda: now)
        emotion_engine = EmotionEngine(
            PostgresEmotionStore(sessions), clock=lambda: now
        )

        current = await engine.current(owner_id, character_id)
        assert current.version == 1

        context = PersonalityExperienceContext(
            turn_id=uuid4(),
            conversation_id=uuid4(),
            user_text="고마워!",
            assistant_text="천만에요.",
        )
        event_id = uuid4()
        applied = await engine.experience(
            owner_id,
            character_id,
            event_id,
            PersonalityProposal(
                tone_tags_add=("warm",),
                tastes_add=("재즈",),
                habits_add=("아침 산책",),
                relationship_delta=RelationshipDelta(warmth=0.05),
            ),
            context=context,
            now=now,
        )
        assert applied.applied and applied.state.version == 2
        duplicate = await engine.experience(
            owner_id,
            character_id,
            event_id,
            PersonalityProposal(relationship_delta=RelationshipDelta(warmth=0.05)),
            context=context,
            now=now,
        )
        assert duplicate.applied is False and duplicate.reason == "duplicate"

        edited = await engine.edit(
            owner_id,
            character_id,
            2,
            PersonalityTraits(
                tone_tags=("calm",),
                tastes=("재즈",),
                habits=("아침 산책",),
                relationship=RelationshipExpression(
                    warmth=0.7, playfulness=0.4, formality=0.3
                ),
            ),
            reason="user edit",
            now=now,
        )
        assert edited.version == 3
        history = await engine.history(owner_id, character_id)
        assert [item.version for item in history] == [3, 2, 1]
        restored = await engine.restore(owner_id, character_id, 1, 3, now=now)
        assert restored.version == 4
        assert restored.traits.tone_tags == ()

        # Claim snapshots the evolved expression for the next turn.
        await engine.edit(
            owner_id,
            character_id,
            4,
            PersonalityTraits(
                tone_tags=("warm",),
                tastes=("재즈",),
                habits=("아침 산책",),
                relationship=RelationshipExpression(
                    warmth=0.65, playfulness=0.35, formality=0.45
                ),
            ),
            reason="user edit",
            now=now,
        )
        await chat.submit(owner_id, uuid4(), "Synthetic memory test", uuid4())
        claim = await chat.claim(owner_id, uuid4())
        assert claim is not None
        assert "warm" in claim.personality_expression
        assert "재즈" in claim.personality_expression
        await chat.finish(claim, "chat.failed", code="test_completed")

        # Calibration applies base + emotion atomically with expected version.
        async def caller(prompt: str) -> str:
            import json

            return json.dumps(
                {
                    "tone": "warm and concise",
                    "system_prompt": "A calm archivist who collects stories.",
                    "emotion": {"valence": 0.2, "affection": 0.03},
                    "reason": "clarified",
                }
            )

        async def apply_emotion(event, delta, reason):
            outcome = await emotion_engine.apply(
                persona_id,
                event,
                __import__("pda_emotion").EmotionProposal(
                    delta=__import__("pda_emotion").EmotionDelta(
                        valence=delta.valence, affection=delta.affection
                    ),
                    reason=reason,
                ),
                source="neutral_calibration",
                context_ref=event,
                now=now,
            )
            return outcome.reason

        service = CalibrationService(
            store, caller, emotion=apply_emotion, clock=lambda: now
        )
        request = NeutralCalibrationRequest(
            expected_version=1,
            tone="warm",
            system_prompt="A librarian from the moon.",
        )
        key = uuid4()
        calibrated = await service.calibrate(
            owner_id, character_id, request, idempotency_key=key
        )
        assert calibrated.status == "succeeded"
        assert calibrated.applied_character_version == 2
        assert calibrated.applied_base_version == 2
        assert calibrated.emotion_event_id is not None
        base_history = await engine.base_history(owner_id, character_id)
        assert [item.version for item in base_history] == [2, 1]
        assert base_history[0].system_prompt == "A calm archivist who collects stories."
        assert base_history[0].editor == "neutral_calibration"
        assert base_history[1].system_prompt == ""
        async with sessions() as session:
            audit = (
                (
                    await session.execute(
                        select(auth_audit).where(
                            auth_audit.c.event == "character.personality_calibrated"
                        )
                    )
                )
                .mappings()
                .all()
            )
        assert len(audit) == 1
        assert "archivist" not in str(dict(audit[0]))
        emotion_events = await emotion_engine.history(persona_id)
        assert emotion_events[0].source == "neutral_calibration"
        repeated = await service.calibrate(
            owner_id, character_id, request, idempotency_key=key
        )
        assert repeated.id == calibrated.id

        restored_base = await engine.restore_base(
            owner_id,
            character_id,
            1,
            calibrated.applied_character_version,
            trace_id=uuid4(),
            now=now,
        )
        assert restored_base.version == 3
        assert restored_base.tone == "concise"
        assert restored_base.system_prompt == ""
    finally:
        await db_engine.dispose()

    db_engine = create_engine(url, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(db_engine)
    try:
        chat = PostgresChat(sessions, ChatCipher({1: b"x" * 32}, 1))
        restarted = PostgresPersonalityStore(sessions, chat)
        state = await restarted.current(owner_id, character_id)
        assert state.version == 5
        assert "warm" in state.traits.tone_tags
        base = await restarted.base_history(owner_id, character_id)
        assert base[0].tone == "concise"
    finally:
        await db_engine.dispose()
