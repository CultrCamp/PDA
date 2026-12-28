import asyncio
import hashlib
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import insert, select, text

from pda_memory import (
    MemoryEngine,
    MemoryLink,
    MemoryProposal,
    MemoryQuery,
    MemoryRevision,
    MemorySource,
    MemoryUnavailable,
    normalize_content,
)
from pda_memory.model import MemoryAccessScope
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.memory import (
    PostgresMemoryStore,
    memory_aad,
    normalized_content_hash,
)
from pda_persistence.schema import (
    auth_audit,
    character_bundle,
    conversation,
    memory,
    outbox,
    owner,
    persona,
    persona_traits,
)
from pda_persistence.settings import ChatCipher


class _CountingCipher(ChatCipher):
    def __init__(self, keys: dict[int, bytes], active_version: int) -> None:
        super().__init__(keys, active_version)
        self.decrypt_calls = 0

    def decrypt(self, content: bytes, version: int, binding: bytes) -> str:
        self.decrypt_calls += 1
        return super().decrypt(content, version, binding)


def test_postgres_memory_round_trip_scope_merge_tombstone_export(
    postgres_dsn: str,
) -> None:
    dsn = postgres_dsn
    asyncio.run(exercise(dsn))


async def exercise(dsn: str) -> None:
    url = dsn
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    assert await apply_migrations(url, Path("migrations"), cipher=cipher) != []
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
        store = PostgresMemoryStore(sessions, cipher)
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
        assert deleted.memory.content == ""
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
        assert len(exported.memories) == 4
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
            expected_tombstones = {
                tombstone.entity_id
                for tombstone in exported.tombstones
                if (
                    access.scope_kind == "owner_shared"
                    and tombstone.entity_id == memory.id
                )
                or (
                    access.scope_kind == "character"
                    and tombstone.entity_id == private.id
                    and access.character_id == character_id
                )
                or (
                    access.scope_kind is None
                    and (
                        (tombstone.entity_id == memory.id)
                        or (
                            tombstone.entity_id == private.id
                            and access.character_id == character_id
                        )
                    )
                )
            }
            assert {item.entity_id for item in scoped.tombstones} == expected_tombstones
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
        restarted = PostgresMemoryStore(sessions, cipher)
        record = await restarted.get(owner_id, memory.id)
        assert record is not None and record.status == "deleted"
        assert record.content == ""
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


def test_postgres_memory_encrypts_content_and_binds_aad(postgres_dsn: str) -> None:
    asyncio.run(_exercise_memory_encryption(postgres_dsn))


async def _exercise_memory_encryption(dsn: str) -> None:
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    assert await apply_migrations(dsn, Path("migrations"), cipher=cipher) != []
    owner_id = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    db_engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(db_engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        store = PostgresMemoryStore(sessions, cipher)
        memory_engine = MemoryEngine(store, clock=lambda: now)
        source = MemorySource(source_kind="manual")
        first_content = "Synthetic memory secret alpha"
        second_content = "Synthetic memory secret beta"
        created = await memory_engine.apply(
            owner_id,
            MemoryProposal(
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                content=first_content,
                sources=(source,),
            ),
            actor="user",
            now=now,
        )
        assert created.applied and created.memory is not None
        memory_id = created.memory.id
        updated = await memory_engine.apply(
            owner_id,
            MemoryProposal(
                op="update",
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                content=second_content,
                sources=(source,),
                existing_id=memory_id,
                expected_version=1,
            ),
            actor="user",
            now=now,
        )
        assert updated.applied and updated.memory is not None

        async with sessions() as session:
            memory_columns = set(
                (
                    await session.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema = 'public' AND table_name = 'memory'"
                        )
                    )
                )
                .scalars()
                .all()
            )
            revision_columns = set(
                (
                    await session.execute(
                        text(
                            "SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema = 'public' "
                            "AND table_name = 'memory_revision'"
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert "content" not in memory_columns
            assert "normalized_content" not in memory_columns
            assert {
                "content_cipher",
                "key_version",
                "normalized_content_hash",
            } <= memory_columns
            assert "content" not in revision_columns
            assert {"content_cipher", "key_version"} <= revision_columns

            row = (
                await session.execute(
                    text(
                        "SELECT content_cipher, key_version, "
                        "normalized_content_hash, status FROM memory WHERE id = :id"
                    ),
                    {"id": memory_id},
                )
            ).one()
            assert row.status == "active"
            assert row.key_version == 1
            assert row.content_cipher is not None
            ciphertext = bytes(row.content_cipher)
            assert b"secret" not in ciphertext
            assert (
                row.normalized_content_hash
                == hashlib.sha256(
                    normalize_content(second_content).encode("utf-8")
                ).hexdigest()
            )
            assert (
                cipher.decrypt(
                    ciphertext,
                    row.key_version,
                    memory_aad("memory", owner_id, memory_id),
                )
                == second_content
            )

            revision_rows = (
                await session.execute(
                    text(
                        "SELECT id, memory_id, content_cipher, key_version "
                        "FROM memory_revision WHERE memory_id = :id "
                        "ORDER BY created_at, id"
                    ),
                    {"id": memory_id},
                )
            ).all()
            assert len(revision_rows) == 2
            decrypted_revisions = set()
            for revision in revision_rows:
                assert revision.key_version == 1
                assert revision.content_cipher is not None
                revision_ciphertext = bytes(revision.content_cipher)
                assert b"secret" not in revision_ciphertext
                decrypted_revisions.add(
                    cipher.decrypt(
                        revision_ciphertext,
                        revision.key_version,
                        memory_aad(
                            "memory_revision",
                            owner_id,
                            revision.id,
                            memory_id=memory_id,
                        ),
                    )
                )
            assert decrypted_revisions == {first_content, second_content}

        assert {
            item.content for item in await store.revisions(owner_id, memory_id)
        } == {first_content, second_content}

        wrong_key = PostgresMemoryStore(
            sessions, ChatCipher({1: bytes(reversed(range(32)))}, 1)
        )
        with pytest.raises(MemoryUnavailable):
            await wrong_key.get(owner_id, memory_id)

        async with sessions() as session, session.begin():
            revision_ids = (
                await session.execute(
                    text(
                        "SELECT id, content_cipher FROM memory_revision "
                        "WHERE memory_id = :id ORDER BY created_at, id"
                    ),
                    {"id": memory_id},
                )
            ).all()
            first_revision, second_revision = revision_ids
            await session.execute(
                text(
                    "UPDATE memory_revision SET content_cipher = :cipher WHERE id = :id"
                ),
                {"cipher": second_revision.content_cipher, "id": first_revision.id},
            )
            await session.execute(
                text(
                    "UPDATE memory_revision SET content_cipher = :cipher WHERE id = :id"
                ),
                {"cipher": first_revision.content_cipher, "id": second_revision.id},
            )
        with pytest.raises(MemoryUnavailable):
            await store.revisions(owner_id, memory_id)

        other = await memory_engine.apply(
            owner_id,
            MemoryProposal(
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                content="Another synthetic memory secret",
                sources=(source,),
            ),
            actor="user",
            now=now,
        )
        assert other.memory is not None
        other_id = other.memory.id
        async with sessions() as session, session.begin():
            first_cipher = (
                await session.execute(
                    text("SELECT content_cipher FROM memory WHERE id = :id"),
                    {"id": memory_id},
                )
            ).scalar_one()
            second_cipher = (
                await session.execute(
                    text("SELECT content_cipher FROM memory WHERE id = :id"),
                    {"id": other_id},
                )
            ).scalar_one()
            await session.execute(
                text("UPDATE memory SET content_cipher = :cipher WHERE id = :id"),
                {"cipher": second_cipher, "id": memory_id},
            )
            await session.execute(
                text("UPDATE memory SET content_cipher = :cipher WHERE id = :id"),
                {"cipher": first_cipher, "id": other_id},
            )
        with pytest.raises(MemoryUnavailable):
            await store.get(owner_id, memory_id)
    finally:
        await db_engine.dispose()


def test_postgres_memory_delete_scrubs_content_and_export_excludes_deleted(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_memory_delete_scrub(postgres_dsn))


async def _exercise_memory_delete_scrub(dsn: str) -> None:
    cipher = ChatCipher({1: bytes(range(32))}, 1)
    assert await apply_migrations(dsn, Path("migrations"), cipher=cipher) != []
    owner_id, persona_id, character_id, conversation_id = (
        uuid4(),
        uuid4(),
        uuid4(),
        uuid4(),
    )
    now = datetime(2026, 12, 22, tzinfo=UTC)
    db_engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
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
        store = PostgresMemoryStore(sessions, cipher)
        memory_engine = MemoryEngine(store, clock=lambda: now)
        source = MemorySource(source_kind="manual")
        content = "Character keeps a synthetic secret."
        created = await memory_engine.apply(
            owner_id,
            MemoryProposal(
                type="relational",
                area="self",
                scope_kind="character",
                character_id=character_id,
                origin_character_id=character_id,
                content=content,
                sources=(source,),
            ),
            actor="memory_role",
            origin_character_id=character_id,
            now=now,
        )
        assert created.applied and created.memory is not None
        memory_id = created.memory.id
        other = await memory_engine.apply(
            owner_id,
            MemoryProposal(
                type="semantic",
                area="personal",
                scope_kind="owner_shared",
                content="Another synthetic shared fact.",
                sources=(source,),
            ),
            actor="user",
            now=now,
        )
        assert other.applied and other.memory is not None
        other_id = other.memory.id
        await store.add_link(
            owner_id,
            MemoryLink(
                id=uuid4(),
                from_memory_id=memory_id,
                to_memory_id=other_id,
                kind="related",
                created_at=now,
            ),
        )
        before = await store.export(owner_id, now)
        assert {item.id for item in before.memories} == {memory_id, other_id}
        assert len(before.revisions) == 2
        assert len(before.links) == 1

        deleted = await memory_engine.apply(
            owner_id,
            MemoryProposal(
                op="delete",
                type="relational",
                area="self",
                scope_kind="character",
                character_id=character_id,
                existing_id=memory_id,
                expected_version=1,
            ),
            actor="user",
            now=now,
        )
        assert deleted.applied and deleted.memory is not None
        assert deleted.memory.status == "deleted"
        assert deleted.memory.content == ""

        async with sessions() as session:
            row = (
                await session.execute(
                    text(
                        "SELECT status, content_cipher, key_version, "
                        "normalized_content_hash FROM memory WHERE id = :id"
                    ),
                    {"id": memory_id},
                )
            ).one()
            assert row.status == "deleted"
            assert row.content_cipher is None
            assert row.key_version is None
            assert (
                row.normalized_content_hash
                == hashlib.sha256(
                    normalize_content(content).encode("utf-8")
                ).hexdigest()
            )
            revision_count = (
                await session.execute(
                    text("SELECT count(*) FROM memory_revision WHERE memory_id = :id"),
                    {"id": memory_id},
                )
            ).scalar_one()
            assert revision_count == 0
            link_count = (
                await session.execute(
                    text(
                        "SELECT count(*) FROM memory_link "
                        "WHERE from_memory_id = :id OR to_memory_id = :id"
                    ),
                    {"id": memory_id},
                )
            ).scalar_one()
            assert link_count == 0
            outbox_topics = (
                (
                    await session.execute(
                        text(
                            "SELECT topic FROM outbox WHERE entity_id = :id "
                            "AND entity_type = 'memory'"
                        ),
                        {"id": memory_id},
                    )
                )
                .scalars()
                .all()
            )
            assert outbox_topics == ["memory.deleted"]

        record = await store.get(owner_id, memory_id)
        assert record is not None
        assert record.status == "deleted"
        assert record.content == ""

        exported = await store.export(owner_id, now)
        assert {item.id for item in exported.memories} == {other_id}
        assert all(item.memory_id != memory_id for item in exported.revisions)
        assert all(item.memory_id == other_id for item in exported.revisions)
        assert exported.links == ()
        assert {item.entity_id for item in exported.tombstones} == {memory_id}
        assert all(
            item.propagation_state == "propagated" for item in exported.tombstones
        )

        recreated = await memory_engine.apply(
            owner_id,
            MemoryProposal(
                type="relational",
                area="self",
                scope_kind="character",
                character_id=character_id,
                origin_character_id=character_id,
                content=content,
                sources=(source,),
            ),
            actor="memory_role",
            origin_character_id=character_id,
            now=now,
        )
        assert recreated.applied is False
        assert recreated.kind == "skipped"
        assert recreated.reason == "tombstoned"
        assert recreated.memory is not None
        assert recreated.memory.id == memory_id
        assert recreated.memory.content == ""
    finally:
        await db_engine.dispose()


def _memory_row(
    *,
    owner_id,
    memory_id,
    revision_id,
    content: str,
    content_cipher: bytes,
    key_version: int,
    updated_at: datetime,
    importance: float = 0.5,
    pinned: bool = False,
) -> dict:
    return {
        "id": memory_id,
        "owner_id": owner_id,
        "scope_kind": "owner_shared",
        "character_id": None,
        "area": "personal",
        "type": "semantic",
        "layer": "long_term",
        "content_cipher": content_cipher,
        "key_version": key_version,
        "normalized_content_hash": normalized_content_hash(content),
        "fact_kind": "explicit",
        "confidence": 0.9,
        "importance": importance,
        "pinned": pinned,
        "status": "active",
        "current_revision_id": revision_id,
        "version": 1,
        "created_at": updated_at,
        "updated_at": updated_at,
    }


def test_postgres_memory_list_bounds_decryption_by_limit_and_batches(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_memory_list_batching(postgres_dsn))


async def _exercise_memory_list_batching(dsn: str) -> None:
    cipher = _CountingCipher({1: bytes(range(32))}, 1)
    assert await apply_migrations(dsn, Path("migrations"), cipher=cipher) != []
    owner_id = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    db_engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(db_engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        total = 120
        entries = [
            {
                "id": uuid4(),
                "revision_id": uuid4(),
                "pinned": False,
                "importance": round(((index * 13) % 11) / 10, 1),
                "updated_at": now + timedelta(seconds=index),
            }
            for index in range(total)
        ]
        entries.sort(
            key=lambda item: (
                not item["pinned"],
                -item["importance"],
                -item["updated_at"].timestamp(),
                str(item["id"]),
            )
        )
        for rank, entry in enumerate(entries):
            content = f"Record {rank:03d} synthetic memory"
            if rank in (5, 6, 7):
                content += " latertoken"
            entry["content"] = content
        rows = []
        for entry in entries:
            content_cipher, key_version = cipher.encrypt(
                entry["content"],
                memory_aad("memory", owner_id, entry["id"]),
            )
            rows.append(
                _memory_row(
                    owner_id=owner_id,
                    memory_id=entry["id"],
                    revision_id=entry["revision_id"],
                    content=entry["content"],
                    content_cipher=content_cipher,
                    key_version=key_version,
                    updated_at=entry["updated_at"],
                    importance=entry["importance"],
                    pinned=entry["pinned"],
                )
            )
        async with sessions() as session, session.begin():
            await session.execute(memory.insert(), rows)
        store = PostgresMemoryStore(sessions, cipher)
        expected_contents = [entry["content"] for entry in entries]

        cipher.decrypt_calls = 0
        listed = await store.list_records(
            owner_id,
            MemoryQuery(limit=5),
            allowed_character_id=None,
            now=now,
        )
        assert [item.content for item in listed] == expected_contents[:5]
        assert cipher.decrypt_calls == 5

        cipher.decrypt_calls = 0
        searched = await store.list_records(
            owner_id,
            MemoryQuery(query="LATERTOKEN", limit=2),
            allowed_character_id=None,
            now=now,
        )
        assert [item.content for item in searched] == expected_contents[5:7]
        assert cipher.decrypt_calls == 7
        assert cipher.decrypt_calls < total
    finally:
        await db_engine.dispose()


def test_postgres_memory_list_isolates_corrupt_rows(
    postgres_dsn: str, caplog: pytest.LogCaptureFixture
) -> None:
    asyncio.run(_exercise_memory_list_corrupt_rows(postgres_dsn, caplog))


async def _exercise_memory_list_corrupt_rows(
    dsn: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING)
    cipher = _CountingCipher({1: bytes(range(32))}, 1)
    assert await apply_migrations(dsn, Path("migrations"), cipher=cipher) != []
    owner_id = uuid4()
    now = datetime(2026, 12, 22, tzinfo=UTC)
    db_engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(db_engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
        rows = []
        valid_contents: dict[int, str] = {}
        for index in range(6):
            content = f"Valid memory {index}"
            if index in (2, 4):
                content += " needle"
            valid_contents[index] = content
            memory_id, revision_id = uuid4(), uuid4()
            content_cipher, key_version = cipher.encrypt(
                content, memory_aad("memory", owner_id, memory_id)
            )
            rows.append(
                _memory_row(
                    owner_id=owner_id,
                    memory_id=memory_id,
                    revision_id=revision_id,
                    content=content,
                    content_cipher=content_cipher,
                    key_version=key_version,
                    updated_at=now + timedelta(seconds=index),
                )
            )
        corrupt_key_id = uuid4()
        corrupt_key_cipher, _ = cipher.encrypt(
            "Corrupt key version needle",
            memory_aad("memory", owner_id, corrupt_key_id),
        )
        rows.append(
            _memory_row(
                owner_id=owner_id,
                memory_id=corrupt_key_id,
                revision_id=uuid4(),
                content="Corrupt key version needle",
                content_cipher=corrupt_key_cipher,
                key_version=99,
                updated_at=now + timedelta(seconds=10),
            )
        )
        corrupt_cipher_id = uuid4()
        rows.append(
            _memory_row(
                owner_id=owner_id,
                memory_id=corrupt_cipher_id,
                revision_id=uuid4(),
                content="Corrupt ciphertext needle",
                content_cipher=bytes(64),
                key_version=1,
                updated_at=now + timedelta(seconds=9),
            )
        )
        async with sessions() as session, session.begin():
            await session.execute(memory.insert(), rows)
        store = PostgresMemoryStore(sessions, cipher)

        cipher.decrypt_calls = 0
        listed = await store.list_records(
            owner_id,
            MemoryQuery(limit=3),
            allowed_character_id=None,
            now=now,
        )
        assert [item.content for item in listed] == [
            valid_contents[5],
            valid_contents[4],
            valid_contents[3],
        ]
        assert cipher.decrypt_calls == 5
        warnings = [
            record
            for record in caplog.records
            if record.name == "pda_persistence.memory"
        ]
        assert len(warnings) == 2
        assert any(str(corrupt_key_id) in record.getMessage() for record in warnings)
        assert any(
            str(corrupt_cipher_id) in record.getMessage() for record in warnings
        )

        caplog.clear()
        cipher.decrypt_calls = 0
        searched = await store.list_records(
            owner_id,
            MemoryQuery(query="NEEDLE", limit=1),
            allowed_character_id=None,
            now=now,
        )
        assert [item.content for item in searched] == [valid_contents[4]]
        assert cipher.decrypt_calls == 4
        warnings = [
            record
            for record in caplog.records
            if record.name == "pda_persistence.memory"
        ]
        assert len(warnings) == 2
    finally:
        await db_engine.dispose()
