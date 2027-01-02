"""Persistence contracts for atomic global character activation (CSI-07, issue #50)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, insert, select

from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.character_store import PostgresCharacters
from pda_persistence.characters import (
    ActiveCharacterState,
    CharacterActivate,
    CharacterConflict,
    CharacterCreate,
    ModelUpdate,
    PersonalityUpdate,
    VoiceUpdate,
    activation_request_hash,
)
from pda_persistence.chat import ChatConflict, ChatMissing
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.postgres import PostgresChat
from pda_persistence.schema import (
    active_character,
    auth_audit,
    character_activation,
    character_bundle,
    chat_job,
    conversation,
    job,
    outbox,
    owner,
    persona,
    persona_traits,
    realtime_event,
)
from pda_persistence.settings import ChatCipher

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


async def _database(dsn: str):
    await apply_migrations(dsn, Path("migrations"))
    cipher = ChatCipher({1: b"x" * 32}, 1)
    engine = create_engine(dsn, pool_size=8, pool_timeout=3.0, command_timeout=5.0)
    sessions = create_sessionmaker(engine)
    return engine, sessions, cipher


async def _owner(sessions, owner_id: UUID) -> None:
    async with sessions() as session, session.begin():
        await session.execute(insert(owner).values(id=owner_id))


async def _seed_characters(sessions, cipher):
    owner_id = uuid4()
    await _owner(sessions, owner_id)
    chat = PostgresChat(sessions, cipher)
    legacy = await chat.ensure_owner_conversation(owner_id)
    store = PostgresCharacters(chat)
    first = await store.create(
        owner_id,
        CharacterCreate(
            name="First",
            model_id="iruka",
            legacy_persona_id=legacy.persona_id,
        ),
    )
    second = await store.create(
        owner_id,
        CharacterCreate(name="Second", model_id="hanaka-haru"),
    )
    return owner_id, chat, store, legacy, first, second


async def _seed_legacy_unmapped(sessions, cipher):
    """Seed an owner with a legacy active conversation and a stored character,
    but no active_character row (pre-mapping state)."""
    owner_id = uuid4()
    await _owner(sessions, owner_id)
    chat = PostgresChat(sessions, cipher)
    legacy = await chat.ensure_owner_conversation(owner_id)
    store = PostgresCharacters(chat)
    character_id = uuid4()
    persona_id = uuid4()
    async with sessions() as session, session.begin():
        await session.execute(
            insert(persona).values(
                id=persona_id, owner_id=owner_id, name="Stored", core_version=1
            )
        )
        await session.execute(
            insert(persona_traits).values(persona_id=persona_id, tone="kind")
        )
        await session.execute(
            insert(character_bundle).values(
                id=character_id,
                owner_id=owner_id,
                persona_id=persona_id,
                name="Stored",
                model_id="iruka",
                rig_path="/models/iruka/rig.json",
            )
        )
    return owner_id, chat, store, legacy, character_id


def test_create_and_update_sync_active_character_without_changing_generation(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_create_sync(postgres_dsn))


async def _exercise_create_sync(dsn: str) -> None:
    engine, sessions, cipher = await _database(dsn)
    try:
        owner_id, _chat, store, _legacy, first, second = await _seed_characters(
            sessions, cipher
        )
        state = await store.active_state(owner_id)
        assert isinstance(state, ActiveCharacterState)
        assert state.character.id == first.id
        assert state.active.character_id == first.id
        assert state.active.bundle_version == 1
        assert state.active.epoch == 1
        assert state.active.version == 1
        assert state.active.updated_at.tzinfo is not None
        assert await store.active(owner_id) == first
        generation = state.active.generation_id

        # Model, personality, and voice edits bump the active bundle version and
        # active version while keeping the same epoch and generation.
        await store.update_model(
            owner_id,
            first.id,
            ModelUpdate(
                expected_version=1,
                model_id="iruka",
                rig_path="/models/iruka/renamed.json",
            ),
        )
        state = await store.active_state(owner_id)
        assert state.active.bundle_version == 2
        assert state.active.version == 2
        assert state.active.epoch == 1
        assert state.active.generation_id == generation

        await store.update_personality(
            owner_id,
            first.id,
            PersonalityUpdate(
                expected_version=2,
                tone="warm and precise",
                system_prompt="A careful archivist.",
            ),
        )
        state = await store.active_state(owner_id)
        assert state.active.bundle_version == 3
        assert state.active.version == 3
        assert state.active.epoch == 1
        assert state.active.generation_id == generation

        await store.update_voice(
            owner_id,
            first.id,
            VoiceUpdate(expected_version=3),
        )
        state = await store.active_state(owner_id)
        assert state.active.bundle_version == 4
        assert state.active.version == 4
        assert state.active.epoch == 1
        assert state.active.generation_id == generation

        # Updating a non-active character does not change the active row.
        await store.update_model(
            owner_id,
            second.id,
            ModelUpdate(
                expected_version=1,
                model_id="hanaka-haru",
                rig_path="/models/hanaka-haru/renamed.json",
            ),
        )
        unchanged = await store.active_state(owner_id)
        assert unchanged.active.bundle_version == 4
        assert unchanged.active.version == 4
        assert unchanged.active.generation_id == generation
    finally:
        await engine.dispose()


def test_create_initial_active_conversation_creates_active_character(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_initial_active(postgres_dsn))


async def _exercise_initial_active(dsn: str) -> None:
    engine, sessions, cipher = await _database(dsn)
    try:
        owner_id = uuid4()
        await _owner(sessions, owner_id)
        chat = PostgresChat(sessions, cipher)
        store = PostgresCharacters(chat)
        created = await store.create(
            owner_id, CharacterCreate(name="Solo", model_id="iruka")
        )
        state = await store.active_state(owner_id)
        assert state.character.id == created.id
        assert state.active.character_id == created.id
        assert state.active.epoch == 1
        assert state.active.version == 1
        assert state.active.bundle_version == 1
    finally:
        await engine.dispose()


def test_activate_character_with_voice_style_description_without_provider(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_activate_voice_style_description(postgres_dsn))


async def _exercise_activate_voice_style_description(dsn: str) -> None:
    engine, sessions, cipher = await _database(dsn)
    try:
        owner_id = uuid4()
        await _owner(sessions, owner_id)
        chat = PostgresChat(sessions, cipher)
        store = PostgresCharacters(chat)
        first = await store.create(
            owner_id, CharacterCreate(name="First", model_id="iruka")
        )
        description = "A calm, low voice with a steady pace."
        target = await store.create(
            owner_id,
            CharacterCreate(
                name="Described",
                model_id="hanaka-haru",
                voice_style_description=f"  {description}  ",
            ),
        )
        assert target.voice.provider_id is None
        assert target.voice.voice_style_description == description
        switched = await store.activate(
            owner_id,
            target.id,
            CharacterActivate(
                expected_version=1,
                expected_epoch=1,
                expected_bundle_version=1,
            ),
            idempotency_key=uuid4(),
        )
        assert switched.character.id == target.id
        assert switched.character.voice.provider_id is None
        assert switched.character.voice.voice_style_description == description
        active = await store.active(owner_id)
        assert active.id == target.id
        assert active.voice.provider_id is None
        assert active.voice.voice_style_description == description
        assert first.voice.voice_style_description is None
    finally:
        await engine.dispose()


def test_activate_switches_atomically_with_events_outbox_audit_and_idempotency(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_activate(postgres_dsn))


async def _exercise_activate(dsn: str) -> None:
    engine, sessions, cipher = await _database(dsn)
    try:
        owner_id, chat, store, legacy, first, second = await _seed_characters(
            sessions, cipher
        )
        before = await store.active_state(owner_id)
        old_conversation = await chat.active(owner_id)
        assert old_conversation.id == legacy.id

        trace_id = uuid4()
        key = uuid4()
        body = CharacterActivate(
            expected_version=1,
            expected_epoch=1,
            expected_bundle_version=1,
        )
        switched = await store.activate(
            owner_id,
            second.id,
            body,
            idempotency_key=key,
            trace_id=trace_id,
            now=NOW,
        )
        assert switched.character.id == second.id
        assert switched.active.character_id == second.id
        assert switched.active.bundle_version == 1
        assert switched.active.epoch == 2
        assert switched.active.version == 2
        assert switched.active.generation_id != before.active.generation_id
        assert switched.active.updated_at == NOW

        # The single active conversation moved to the target character.
        new_active = await chat.active(owner_id)
        assert new_active.id != old_conversation.id
        assert new_active.character_id == second.id
        assert new_active.persona_id == second.persona_id
        old_row = await chat.conversation(owner_id, old_conversation.id)
        assert old_row.active is False
        async with sessions() as session:
            active_rows = (
                await session.execute(
                    select(conversation.c.id).where(
                        conversation.c.owner_id == owner_id,
                        conversation.c.active.is_(True),
                    )
                )
            ).all()
            assert len(active_rows) == 1

        # Durable owner events: character.changed then conversation.changed.
        events = await chat.owner_events(owner_id, 0, 10)
        assert [event.type for event in events] == [
            "character.changed",
            "conversation.changed",
        ]
        character_event = events[0]
        assert character_event.trace_id == trace_id
        assert character_event.occurred_at == NOW
        assert character_event.stream_id == owner_id
        assert character_event.payload == {
            "character_id": str(second.id),
            "bundle_version": 1,
            "persona_id": str(second.persona_id),
            "generation_id": str(switched.active.generation_id),
            "epoch": 2,
            "active_version": 2,
            "conversation_id": str(new_active.id),
            "event_seq": 0,
            "previous": {
                "character_id": str(first.id),
                "bundle_version": 1,
                "generation_id": str(before.active.generation_id),
                "epoch": 1,
            },
        }
        assert "system_prompt" not in str(character_event.payload)
        conversation_event = events[1]
        assert conversation_event.payload == {
            "conversation_id": str(new_active.id),
            "active": True,
            "ephemeral": False,
            "event_seq": 0,
        }

        async with sessions() as session:
            outbox_rows = (
                (
                    await session.execute(
                        select(outbox).where(outbox.c.owner_id == owner_id)
                    )
                )
                .mappings()
                .all()
            )
            assert len(outbox_rows) == 1
            row = outbox_rows[0]
            assert row["topic"] == "character.changed"
            assert row["entity_type"] == "character"
            assert row["entity_id"] == second.id
            assert row["schema_version"] == 1
            assert row["trace_id"] == trace_id
            assert row["payload"] == character_event.payload

            audit = (
                (
                    await session.execute(
                        select(auth_audit).where(
                            auth_audit.c.event == "character.activated"
                        )
                    )
                )
                .mappings()
                .all()
            )
            assert len(audit) == 1
            assert audit[0]["actor_id"] == owner_id
            assert audit[0]["target_id"] == str(second.id)
            assert audit[0]["trace_id"] == trace_id

            receipt = (
                (
                    await session.execute(
                        select(character_activation).where(
                            character_activation.c.owner_id == owner_id,
                            character_activation.c.idempotency_key == key,
                        )
                    )
                )
                .mappings()
                .one()
            )
            assert receipt["character_id"] == second.id
            assert receipt["bundle_version"] == 1
            assert receipt["generation_id"] == switched.active.generation_id
            assert receipt["epoch"] == 2
            assert receipt["active_version"] == 2
            assert bytes(receipt["request_hash"]) == activation_request_hash(
                second.id, body
            )

        # Same idempotency key and body replays the durable state with no new effects.
        replay = await store.activate(
            owner_id,
            second.id,
            body,
            idempotency_key=key,
            trace_id=uuid4(),
        )
        assert replay == switched
        assert len(await chat.owner_events(owner_id, 0, 10)) == 2
        # Same key with a different request body is rejected.
        with pytest.raises(CharacterConflict, match="character_request_conflict"):
            await store.activate(
                owner_id,
                first.id,
                CharacterActivate(expected_version=2, expected_epoch=2),
                idempotency_key=key,
            )
        assert (await store.active(owner_id)).id == second.id

        # Stale expected version/epoch is rejected without changing state.
        with pytest.raises(CharacterConflict, match="active_character_conflict"):
            await store.activate(
                owner_id,
                first.id,
                CharacterActivate(expected_version=1, expected_epoch=2),
                idempotency_key=uuid4(),
            )
        with pytest.raises(CharacterConflict, match="active_character_conflict"):
            await store.activate(
                owner_id,
                first.id,
                CharacterActivate(expected_version=2, expected_epoch=1),
                idempotency_key=uuid4(),
            )
        # Expected/prevalidated bundle version mismatch is rejected.
        with pytest.raises(CharacterConflict, match="character_version_conflict"):
            await store.activate(
                owner_id,
                first.id,
                CharacterActivate(
                    expected_version=2, expected_epoch=2, expected_bundle_version=99
                ),
                idempotency_key=uuid4(),
            )
        with pytest.raises(CharacterConflict, match="character_version_conflict"):
            await store.activate(
                owner_id,
                first.id,
                CharacterActivate(expected_version=2, expected_epoch=2),
                idempotency_key=uuid4(),
                prevalidated_bundle_version=99,
            )
        # Unknown target is rejected.
        with pytest.raises(ChatMissing):
            await store.activate(
                owner_id,
                uuid4(),
                CharacterActivate(expected_version=2, expected_epoch=2),
                idempotency_key=uuid4(),
            )
        # The durable state and event count remain unchanged after failures.
        assert (await store.active(owner_id)).id == second.id
        assert len(await chat.owner_events(owner_id, 0, 10)) == 2
    finally:
        await engine.dispose()


def test_activate_noop_records_receipt_without_bump_event_or_cancel(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_noop(postgres_dsn))


async def _exercise_noop(dsn: str) -> None:
    engine, sessions, cipher = await _database(dsn)
    try:
        owner_id, chat, store, _legacy, first, _second = await _seed_characters(
            sessions, cipher
        )
        state = await store.active_state(owner_id)
        # A queued turn in the already active conversation must not be cancelled.
        turn = await chat.submit(owner_id, uuid4(), "Pending noop", uuid4())
        key = uuid4()
        body = CharacterActivate(expected_version=1, expected_epoch=1)
        result = await store.activate(
            owner_id,
            first.id,
            body,
            idempotency_key=key,
            trace_id=uuid4(),
        )
        assert result == state
        assert await chat.owner_events(owner_id, 0, 10) == []
        async with sessions() as session:
            row = (
                (
                    await session.execute(
                        select(chat_job).where(chat_job.c.id == turn.id)
                    )
                )
                .mappings()
                .one()
            )
        assert row["state"] == "queued"
        assert row["cancel_requested"] is False
        async with sessions() as session:
            receipt = (
                (
                    await session.execute(
                        select(character_activation).where(
                            character_activation.c.owner_id == owner_id,
                            character_activation.c.idempotency_key == key,
                        )
                    )
                )
                .mappings()
                .one()
            )
            assert receipt["generation_id"] == state.active.generation_id
            assert receipt["epoch"] == state.active.epoch
            assert receipt["active_version"] == state.active.version
            assert receipt["bundle_version"] == state.active.bundle_version
    finally:
        await engine.dispose()


def test_activate_cancels_queued_and_requests_running_cancel_without_touching_jobs(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_cancel_jobs(postgres_dsn))


async def _exercise_cancel_jobs(dsn: str) -> None:
    engine, sessions, cipher = await _database(dsn)
    try:
        owner_id, chat, store, _legacy, first, second = await _seed_characters(
            sessions, cipher
        )
        await chat.submit(owner_id, uuid4(), "Running turn", uuid4())
        running_claim = await chat.claim(owner_id, uuid4())
        assert running_claim is not None
        # Queue another turn behind the running one; it must be cancelled.
        queued_turn = await chat.submit(owner_id, uuid4(), "Queued behind", uuid4())
        specialist_job_id = uuid4()
        async with sessions() as session, session.begin():
            await session.execute(
                insert(job).values(
                    id=specialist_job_id,
                    owner_id=owner_id,
                    kind="synthetic.specialist",
                    origin_character_id=first.id,
                    scope_kind="character",
                    bundle_version=1,
                    generation_id=uuid4(),
                    priority_base=3,
                    priority_effective=3,
                    state="queued",
                    idempotency_key="synthetic-specialist",
                    request_hash="hash",
                    max_attempts=3,
                    sequence=1,
                )
            )
        async with sessions() as session:
            before_running = (
                (
                    await session.execute(
                        select(chat_job).where(chat_job.c.id == running_claim.turn.id)
                    )
                )
                .mappings()
                .one()
            )
        assert before_running["lease_owner"] == running_claim.worker_id
        assert before_running["lease_until"] is not None

        switched = await store.activate(
            owner_id,
            second.id,
            CharacterActivate(expected_version=1, expected_epoch=1),
            idempotency_key=uuid4(),
            trace_id=uuid4(),
        )
        assert switched.character.id == second.id

        async with sessions() as session:
            queued_row = (
                (
                    await session.execute(
                        select(chat_job).where(chat_job.c.id == queued_turn.id)
                    )
                )
                .mappings()
                .one()
            )
            assert queued_row["state"] == "cancelled"
            assert queued_row["checkpoint"] == "terminal"
            assert queued_row["error_code"] == "character_switched"
            assert queued_row["lease_owner"] is None

            running_row = (
                (
                    await session.execute(
                        select(chat_job).where(chat_job.c.id == running_claim.turn.id)
                    )
                )
                .mappings()
                .one()
            )
            assert running_row["state"] == "running"
            assert running_row["cancel_requested"] is True
            assert running_row["version"] == before_running["version"] + 1
            # Lease and LLM slot ownership are never cleared by a switch.
            assert running_row["lease_owner"] == before_running["lease_owner"]
            assert running_row["lease_until"] == before_running["lease_until"]

            specialist = (
                (
                    await session.execute(
                        select(job).where(job.c.id == specialist_job_id)
                    )
                )
                .mappings()
                .one()
            )
            assert specialist["state"] == "queued"
            assert specialist["origin_character_id"] == first.id
            assert specialist["bundle_version"] == 1
            assert specialist["version"] == 1

            chat_events = (
                (
                    await session.execute(
                        select(realtime_event).where(
                            realtime_event.c.owner_id == owner_id
                        )
                    )
                )
                .mappings()
                .all()
            )
        assert any(event["type"] == "character.changed" for event in chat_events)

        # Cancelling a turn in the now-inactive conversation still succeeds.
        cancelled = await chat.cancel(owner_id, queued_turn.id)
        assert cancelled.id == queued_turn.id
        assert cancelled.state == "cancelled"
        # Running turn cancellation only requests cancellation and keeps the lease.
        running_cancel = await chat.cancel(owner_id, running_claim.turn.id)
        assert running_cancel.state == "running"
        assert running_cancel.version == before_running["version"] + 1
        # Foreign owner cannot cancel the owner's turn.
        with pytest.raises(ChatMissing):
            await chat.cancel(uuid4(), running_claim.turn.id)
        # Finish the running turn after its stream drains.
        await chat.finish(running_claim, "chat.completed", reply="Drained")
    finally:
        await engine.dispose()


def test_submit_attaches_active_character_generation_and_none_without_row(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_submit_generation(postgres_dsn))


async def _exercise_submit_generation(dsn: str) -> None:
    engine, sessions, cipher = await _database(dsn)
    try:
        owner_id, chat, store, _legacy, first, second = await _seed_characters(
            sessions, cipher
        )
        state = await store.active_state(owner_id)
        turn = await chat.submit(owner_id, uuid4(), "First turn", uuid4())
        assert turn.character_generation_id == state.active.generation_id
        claim = await chat.claim(owner_id, uuid4())
        assert claim is not None
        await chat.finish(claim, "chat.failed", code="synthetic")

        switched = await store.activate(
            owner_id,
            second.id,
            CharacterActivate(expected_version=1, expected_epoch=1),
            idempotency_key=uuid4(),
            trace_id=uuid4(),
        )
        next_turn = await chat.submit(owner_id, uuid4(), "Second turn", uuid4())
        assert next_turn.character_generation_id == switched.active.generation_id

        # Without an active character row, turns still submit without a generation.
        async with sessions() as session, session.begin():
            await session.execute(
                delete(active_character).where(active_character.c.owner_id == owner_id)
            )
        legacy_turn = await chat.submit(owner_id, uuid4(), "Legacy turn", uuid4())
        assert legacy_turn.character_generation_id is None
        assert first.id != second.id
    finally:
        await engine.dispose()


def test_replacing_active_conversation_never_bumps_epoch_or_generation(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_replacement(postgres_dsn))


async def _exercise_replacement(dsn: str) -> None:
    engine, sessions, cipher = await _database(dsn)
    try:
        owner_id, chat, store, legacy, _first, _second = await _seed_characters(
            sessions, cipher
        )
        before = await store.active_state(owner_id)
        archived = await chat.archive_conversation(owner_id, legacy.id, NOW)
        assert archived.active is False
        replacement = await chat.active(owner_id)
        assert replacement.id != legacy.id
        assert replacement.character_id == before.character.id
        after = await store.active_state(owner_id)
        assert after.active.epoch == before.active.epoch
        assert after.active.version == before.active.version
        assert after.active.generation_id == before.active.generation_id
        assert after.active.character_id == before.active.character_id

        deleted = await chat.delete_conversation(owner_id, replacement.id, NOW)
        assert deleted is None
        after_delete = await store.active_state(owner_id)
        assert after_delete.active.epoch == before.active.epoch
        assert after_delete.active.generation_id == before.active.generation_id
        assert after_delete.active.version == before.active.version
    finally:
        await engine.dispose()


def test_activate_binds_legacy_unmapped_owner_and_rejects_stale_expectation(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_legacy_unmapped_activation(postgres_dsn))


async def _exercise_legacy_unmapped_activation(dsn: str) -> None:
    engine, sessions, cipher = await _database(dsn)
    try:
        owner_id, chat, store, legacy, character_id = await _seed_legacy_unmapped(
            sessions, cipher
        )
        with pytest.raises(CharacterConflict, match="character_mapping_required"):
            await store.active_state(owner_id)
        # A queued turn in the legacy unmapped conversation is cancelled on bind.
        legacy_turn = await chat.submit(owner_id, uuid4(), "Legacy turn", uuid4())
        assert legacy_turn.character_generation_id is None

        # Stale expectations are rejected before any state is created.
        for version, epoch in ((2, 1), (1, 2)):
            with pytest.raises(CharacterConflict, match="active_character_conflict"):
                await store.activate(
                    owner_id,
                    character_id,
                    CharacterActivate(expected_version=version, expected_epoch=epoch),
                    idempotency_key=uuid4(),
                )
        async with sessions() as session:
            assert (
                await session.scalar(
                    select(active_character.c.owner_id).where(
                        active_character.c.owner_id == owner_id
                    )
                )
            ) is None
        assert (await chat.active(owner_id)).id == legacy.id

        trace_id = uuid4()
        key = uuid4()
        body = CharacterActivate(
            expected_version=1,
            expected_epoch=1,
            expected_bundle_version=1,
        )
        switched = await store.activate(
            owner_id,
            character_id,
            body,
            idempotency_key=key,
            trace_id=trace_id,
            now=NOW,
        )
        assert switched.character.id == character_id
        assert switched.active.character_id == character_id
        assert switched.active.bundle_version == 1
        assert switched.active.epoch == 1
        assert switched.active.version == 1
        assert switched.active.updated_at == NOW
        generation = switched.active.generation_id

        new_active = await chat.active(owner_id)
        assert new_active.id != legacy.id
        assert new_active.character_id == character_id
        old_row = await chat.conversation(owner_id, legacy.id)
        assert old_row.active is False

        async with sessions() as session:
            active_rows = (
                await session.execute(
                    select(conversation.c.id).where(
                        conversation.c.owner_id == owner_id,
                        conversation.c.active.is_(True),
                    )
                )
            ).all()
            assert len(active_rows) == 1
            turn_row = (
                (
                    await session.execute(
                        select(chat_job).where(chat_job.c.id == legacy_turn.id)
                    )
                )
                .mappings()
                .one()
            )
            assert turn_row["state"] == "cancelled"
            assert turn_row["checkpoint"] == "terminal"
            assert turn_row["error_code"] == "character_switched"

            outbox_rows = (
                (
                    await session.execute(
                        select(outbox).where(outbox.c.owner_id == owner_id)
                    )
                )
                .mappings()
                .all()
            )
            assert len(outbox_rows) == 1
            assert outbox_rows[0]["topic"] == "character.changed"
            assert outbox_rows[0]["payload"]["previous"] is None

            audit = (
                (
                    await session.execute(
                        select(auth_audit).where(
                            auth_audit.c.event == "character.activated"
                        )
                    )
                )
                .mappings()
                .all()
            )
            assert len(audit) == 1
            assert audit[0]["actor_id"] == owner_id
            assert audit[0]["target_id"] == str(character_id)

            receipt = (
                (
                    await session.execute(
                        select(character_activation).where(
                            character_activation.c.owner_id == owner_id,
                            character_activation.c.idempotency_key == key,
                        )
                    )
                )
                .mappings()
                .one()
            )
            assert receipt["character_id"] == character_id
            assert receipt["bundle_version"] == 1
            assert receipt["generation_id"] == generation
            assert receipt["epoch"] == 1
            assert receipt["active_version"] == 1

        events = await chat.owner_events(owner_id, 0, 10)
        assert [event.type for event in events] == [
            "character.changed",
            "conversation.changed",
        ]
        assert events[0].payload["previous"] is None
        assert events[0].payload["epoch"] == 1
        assert events[0].payload["active_version"] == 1
        assert events[0].payload["generation_id"] == str(generation)
        assert events[0].payload["conversation_id"] == str(new_active.id)
        assert events[1].payload["conversation_id"] == str(new_active.id)
    finally:
        await engine.dispose()


def test_submit_rechecks_active_conversation_after_concurrent_switch(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_submit_rechecks_active(postgres_dsn))


async def _exercise_submit_rechecks_active(dsn: str) -> None:
    engine, sessions, cipher = await _database(dsn)
    try:
        owner_id, chat, store, legacy, _first, second = await _seed_characters(
            sessions, cipher
        )
        gate = asyncio.Event()

        async def activate_second() -> ActiveCharacterState:
            await gate.wait()
            return await store.activate(
                owner_id,
                second.id,
                CharacterActivate(expected_version=1, expected_epoch=1),
                idempotency_key=uuid4(),
                trace_id=uuid4(),
            )

        async def submit_turn():
            await gate.wait()
            return await chat.submit(owner_id, uuid4(), "After switch", uuid4())

        activate_task = asyncio.create_task(activate_second())
        submit_task = asyncio.create_task(submit_turn())
        gate.set()
        switched, turn = await asyncio.wait_for(
            asyncio.gather(activate_task, submit_task), timeout=10
        )
        assert switched.character.id == second.id
        new_active = await chat.active(owner_id)
        assert new_active.id != legacy.id

        async with sessions() as session:
            new_jobs = (
                (
                    await session.execute(
                        select(chat_job).where(
                            chat_job.c.conversation_id == new_active.id
                        )
                    )
                )
                .mappings()
                .all()
            )
            old_jobs = (
                (
                    await session.execute(
                        select(chat_job).where(chat_job.c.conversation_id == legacy.id)
                    )
                )
                .mappings()
                .all()
            )
        # The concurrent switch and submit serialize atomically: a turn either
        # lands on the newly active conversation or is cancelled on the old one.
        if turn.conversation_id == legacy.id:
            assert [row["id"] for row in old_jobs] == [turn.id]
            assert old_jobs[0]["state"] == "cancelled"
            assert old_jobs[0]["checkpoint"] == "terminal"
            assert old_jobs[0]["error_code"] == "character_switched"
            assert new_jobs == []
        else:
            assert turn.conversation_id == new_active.id
            assert [row["id"] for row in new_jobs] == [turn.id]
            assert new_jobs[0]["state"] == "queued"
            assert old_jobs == []
    finally:
        await engine.dispose()


def test_submit_replay_after_character_switch_returns_original_turn(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_replay_after_switch(postgres_dsn))


async def _exercise_replay_after_switch(dsn: str) -> None:
    engine, sessions, cipher = await _database(dsn)
    try:
        owner_id, chat, store, legacy, _first, second = await _seed_characters(
            sessions, cipher
        )
        key = uuid4()
        original = await chat.submit(owner_id, key, "Original request", uuid4())
        assert original.conversation_id == legacy.id
        await store.activate(
            owner_id,
            second.id,
            CharacterActivate(expected_version=1, expected_epoch=1),
            idempotency_key=uuid4(),
            trace_id=uuid4(),
        )
        new_active = await chat.active(owner_id)
        assert new_active.id != legacy.id
        replay = await chat.submit(owner_id, key, "Original request", uuid4())
        assert replay.id == original.id
        assert replay.conversation_id == legacy.id
        with pytest.raises(ChatConflict):
            await chat.submit(owner_id, key, "Changed request", uuid4())
        async with sessions() as session:
            new_jobs = (
                await session.execute(
                    select(chat_job.c.id).where(
                        chat_job.c.conversation_id == new_active.id
                    )
                )
            ).all()
            old_jobs = (
                await session.execute(
                    select(chat_job.c.id).where(chat_job.c.conversation_id == legacy.id)
                )
            ).all()
        assert new_jobs == []
        assert len(old_jobs) == 1
    finally:
        await engine.dispose()
