import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, select
from sqlalchemy.exc import IntegrityError

from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.character_speech import (
    InMemorySpeechProfiles,
    PostgresSpeechProfiles,
    SpeechProfileConflict,
)
from pda_persistence.chat import ChatMissing
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.schema import (
    auth_audit,
    character_bundle,
    character_speech_profile,
    owner,
    persona,
    persona_traits,
)
from pda_speech import default_profile
from pda_speech.profile import (
    BaselineProsody,
    EmotionOverride,
    ExpressionPolicy,
    ExpressionProfile,
    SpeechBindingUpdate,
    SpeechProfileUpdate,
    VocalHabits,
)

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=UTC)
FALLBACK_PROVIDER_ID = UUID("cccccccc-cccc-cccc-cccc-cccccccccccc")


def _update(expected_version: int, **overrides) -> SpeechProfileUpdate:
    fields: dict[str, Any] = {
        "expression": ExpressionProfile(
            expressiveness=0.7,
            warmth=0.91,
            playfulness=0.45,
            assertiveness=0.4,
            formality=0.65,
            emotional_restraint=0.5,
        ),
        "baseline": BaselineProsody(
            language="ko-KR",
            speaking_rate=1.02,
            pitch_offset_semitones=-1.5,
            pitch_variation=0.4,
            volume_gain_db=-2.0,
            breathiness=0.25,
        ),
        "habits": VocalHabits(
            nonverbal_hesitation=0.2,
            laughter=0.3,
            sigh=0.05,
            dramatic_pauses=0.25,
        ),
        "expression_policy": ExpressionPolicy(
            max_intensity=0.8,
            transition_smoothing=0.6,
            preserve_voice_identity=True,
        ),
        "emotion_overrides": {
            "joy": EmotionOverride(
                intensity_multiplier=0.9,
                speaking_rate_multiplier=1.1,
            )
        },
        "disabled_vocalizations": ("sigh", "laughter"),
        "dsp_allowed": True,
        "required_features": ("style", "language"),
        "fallback_bindings": (
            SpeechBindingUpdate(
                provider_id=FALLBACK_PROVIDER_ID,
                model_id="fallback-model",
                voice="fallback-voice",
                language="ko-KR",
                region="us-east-1",
            ),
        ),
    }
    fields.update(overrides)
    return SpeechProfileUpdate.model_validate(
        cast(Any, {"expected_version": expected_version, **fields})
    )


async def _seed_owner_character(
    sessions, owner_id: UUID, character_id: UUID, *, name: str
) -> None:
    persona_id = uuid4()
    async with sessions() as session, session.begin():
        await session.execute(insert(owner).values(id=owner_id))
        await session.execute(
            insert(persona).values(
                id=persona_id,
                owner_id=owner_id,
                name=name,
                core_version=1,
            )
        )
        await session.execute(
            insert(persona_traits).values(persona_id=persona_id, tone="calm")
        )
        await session.execute(
            insert(character_bundle).values(
                id=character_id,
                owner_id=owner_id,
                persona_id=persona_id,
                name=name,
                model_id="iruka",
                rig_path="/models/iruka/rig.json",
            )
        )


async def _add_character(
    sessions, owner_id: UUID, character_id: UUID, *, name: str
) -> None:
    persona_id = uuid4()
    async with sessions() as session, session.begin():
        await session.execute(
            insert(persona).values(
                id=persona_id,
                owner_id=owner_id,
                name=name,
                core_version=1,
            )
        )
        await session.execute(
            insert(persona_traits).values(persona_id=persona_id, tone="calm")
        )
        await session.execute(
            insert(character_bundle).values(
                id=character_id,
                owner_id=owner_id,
                persona_id=persona_id,
                name=name,
                model_id="iruka",
                rig_path="/models/iruka/rig.json",
            )
        )


def test_character_speech_profile_persistence(postgres_dsn: str) -> None:
    asyncio.run(_exercise_postgres(postgres_dsn))


async def _exercise_postgres(dsn: str) -> None:
    await apply_migrations(dsn, Path("migrations"))
    owner_id = uuid4()
    character_id = uuid4()
    other_character_id = uuid4()
    engine = create_engine(dsn, pool_size=8, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        await _seed_owner_character(
            sessions, owner_id, character_id, name="Synthetic Speech"
        )
        await _add_character(
            sessions, owner_id, other_character_id, name="Synthetic Other"
        )
        store = PostgresSpeechProfiles(sessions, clock=lambda: NOW)

        default = await store.get(owner_id, character_id)
        assert default.version == 0
        assert default.character_id == str(character_id)
        assert default.schema_version == "1.0"
        assert default.disabled_vocalizations == ()

        # DB check constraints reject malformed rows.
        with pytest.raises(IntegrityError):
            async with sessions() as session, session.begin():
                await session.execute(
                    insert(character_speech_profile).values(
                        character_id=character_id,
                        owner_id=owner_id,
                        version=0,
                        profile=default.model_dump(mode="json"),
                        updated_at=NOW,
                    )
                )
        with pytest.raises(IntegrityError):
            async with sessions() as session, session.begin():
                await session.execute(
                    insert(character_speech_profile).values(
                        character_id=character_id,
                        owner_id=owner_id,
                        version=1,
                        profile={"character_id": str(character_id)},
                        updated_at=NOW,
                    )
                )

        first_trace = uuid4()
        updated = await store.update(
            owner_id,
            character_id,
            _update(0),
            trace_id=first_trace,
        )
        assert updated.version == 1
        assert updated.updated_at == NOW
        assert updated.expression.warmth == 0.91
        assert updated.baseline.language == "ko-KR"
        assert updated.baseline.speaking_rate == 1.02
        assert updated.habits.laughter == 0.3
        assert updated.expression_policy.max_intensity == 0.8
        assert updated.emotion_overrides["joy"] == EmotionOverride(
            intensity_multiplier=0.9,
            speaking_rate_multiplier=1.1,
        )
        assert updated.disabled_vocalizations == ("laughter", "sigh")
        assert updated.dsp_allowed is True
        assert updated.required_features == ("language", "style")
        assert len(updated.fallback_bindings) == 1
        assert updated.fallback_bindings[0].role == "fallback"
        assert updated.fallback_bindings[0].provider_id == FALLBACK_PROVIDER_ID
        assert updated.fallback_bindings[0].model_id == "fallback-model"
        assert updated.fallback_bindings[0].voice == "fallback-voice"
        assert updated.fallback_bindings[0].language == "ko-KR"
        assert updated.fallback_bindings[0].region == "us-east-1"
        assert updated.fallback_bindings[0].configuration_version == 1

        fetched = await store.get(owner_id, character_id)
        assert fetched == updated

        async with sessions() as session:
            audits = (
                (
                    await session.execute(
                        select(auth_audit).where(auth_audit.c.trace_id == first_trace)
                    )
                )
                .mappings()
                .all()
            )
        assert len(audits) == 1
        audit = dict(audits[0])
        assert audit["event"] == "character.speech_profile_updated"
        assert audit["outcome"] == "ok"
        assert audit["actor_id"] == owner_id
        assert audit["target_id"] == str(character_id)
        assert audit["status_code"] == 200
        assert "ko-KR" not in str(audit)
        assert "0.91" not in str(audit)

        second = await store.update(
            owner_id,
            character_id,
            _update(
                1,
                baseline=BaselineProsody(language="en-US", speaking_rate=1.05),
                disabled_vocalizations=("hesitation",),
            ),
        )
        assert second.version == 2
        assert second.baseline.language == "en-US"
        assert second.disabled_vocalizations == ("hesitation",)
        assert second.fallback_bindings[0].configuration_version == 2
        assert await store.get(owner_id, character_id) == second

        with pytest.raises(
            SpeechProfileConflict, match="speech_profile_version_conflict"
        ):
            await store.update(owner_id, character_id, _update(1))
        assert await store.get(owner_id, character_id) == second

        # Existing character without a stored row starts at version 0.
        with pytest.raises(
            SpeechProfileConflict, match="speech_profile_version_conflict"
        ):
            await store.update(owner_id, other_character_id, _update(1))

        # Unknown owner/character pairs and other owners are missing.
        with pytest.raises(ChatMissing):
            await store.get(uuid4(), character_id)
        with pytest.raises(ChatMissing):
            await store.get(owner_id, uuid4())
        with pytest.raises(ChatMissing):
            await store.update(uuid4(), character_id, _update(0))
        with pytest.raises(ChatMissing):
            await store.update(owner_id, uuid4(), _update(0))

        async with sessions() as session:
            rows = (
                (
                    await session.execute(
                        select(auth_audit).where(auth_audit.c.event != "auth.migrated")
                    )
                )
                .mappings()
                .all()
            )
        assert len(rows) == 2
        assert all(row["event"] == "character.speech_profile_updated" for row in rows)
    finally:
        await engine.dispose()


def test_character_speech_profile_recovers_from_corrupted_row(
    postgres_dsn: str, caplog
) -> None:
    caplog.set_level("WARNING")
    asyncio.run(_exercise_corrupted_row(postgres_dsn, caplog))


async def _exercise_corrupted_row(dsn: str, caplog) -> None:
    await apply_migrations(dsn, Path("migrations"))
    owner_id = uuid4()
    character_id = uuid4()
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        await _seed_owner_character(
            sessions, owner_id, character_id, name="Synthetic Corrupt"
        )
        async with sessions() as session, session.begin():
            await session.execute(
                insert(character_speech_profile).values(
                    character_id=character_id,
                    owner_id=owner_id,
                    version=3,
                    profile={
                        "schema_version": "1.0",
                        "character_id": str(character_id),
                        "corrupt_marker": "SECRET_CORRUPT",
                    },
                    updated_at=NOW,
                )
            )
        store = PostgresSpeechProfiles(sessions, clock=lambda: NOW)
        recovered = await store.get(owner_id, character_id)
        assert recovered.version == 3
        assert recovered.character_id == str(character_id)
        assert recovered == default_profile(character_id).model_copy(
            update={"version": 3}
        )
        assert "SECRET_CORRUPT" not in caplog.text
        assert "speech_profile_corrupted" in caplog.text

        repaired = await store.update(owner_id, character_id, _update(3))
        assert repaired.version == 4
        assert repaired.expression.warmth == 0.91
        assert await store.get(owner_id, character_id) == repaired
    finally:
        await engine.dispose()


def test_character_speech_profile_recovers_from_version_and_character_mismatch(
    postgres_dsn: str, caplog
) -> None:
    caplog.set_level("WARNING")
    asyncio.run(_exercise_row_mismatch_recovery(postgres_dsn, caplog))


async def _exercise_row_mismatch_recovery(dsn: str, caplog) -> None:
    await apply_migrations(dsn, Path("migrations"))
    owner_id = uuid4()
    character_id = uuid4()
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        await _seed_owner_character(
            sessions, owner_id, character_id, name="Synthetic Mismatch"
        )
        mismatched_version = default_profile(character_id, updated_at=NOW).model_copy(
            update={"version": 4}
        )
        mismatched_character = default_profile(uuid4(), updated_at=NOW).model_copy(
            update={"version": 5}
        )
        async with sessions() as session, session.begin():
            await session.execute(
                insert(character_speech_profile).values(
                    character_id=character_id,
                    owner_id=owner_id,
                    version=5,
                    profile=mismatched_version.model_dump(mode="json"),
                    updated_at=NOW,
                )
            )
        store = PostgresSpeechProfiles(sessions, clock=lambda: NOW)
        recovered_version = await store.get(owner_id, character_id)
        assert recovered_version == default_profile(character_id).model_copy(
            update={"version": 5}
        )
        assert "speech_profile_corrupted" in caplog.text

        caplog.clear()
        async with sessions() as session, session.begin():
            await session.execute(
                character_speech_profile.update()
                .where(character_speech_profile.c.character_id == character_id)
                .values(
                    version=5,
                    profile=mismatched_character.model_dump(mode="json"),
                    updated_at=NOW,
                )
            )
        recovered_character = await store.get(owner_id, character_id)
        assert recovered_character == default_profile(character_id).model_copy(
            update={"version": 5}
        )
        assert recovered_character.character_id == str(character_id)
        assert "speech_profile_corrupted" in caplog.text
    finally:
        await engine.dispose()


def test_in_memory_speech_profiles_versioning_and_ownership() -> None:
    asyncio.run(_exercise_memory())


async def _exercise_memory() -> None:
    owner_id = uuid4()
    character_id = uuid4()
    known = {(owner_id, character_id)}

    class Characters:
        async def get(self, owner: UUID, character: UUID) -> object:
            if (owner, character) not in known:
                raise ChatMissing
            return object()

    store = InMemorySpeechProfiles(Characters(), clock=lambda: NOW)
    assert (await store.get(owner_id, character_id)).version == 0
    assert store.profiles == {}

    updated = await store.update(owner_id, character_id, _update(0))
    assert updated.version == 1
    assert updated.disabled_vocalizations == ("laughter", "sigh")
    assert updated.dsp_allowed is True
    assert updated.required_features == ("language", "style")
    assert updated.fallback_bindings[0].configuration_version == 1
    assert await store.get(owner_id, character_id) == updated
    assert len(store.profiles) == 1

    with pytest.raises(SpeechProfileConflict, match="speech_profile_version_conflict"):
        await store.update(owner_id, character_id, _update(0))

    second = await store.update(owner_id, character_id, _update(1))
    assert second.version == 2
    assert second.fallback_bindings[0].configuration_version == 2
    assert await store.get(owner_id, character_id) == second

    with pytest.raises(ChatMissing):
        await store.get(uuid4(), character_id)
    with pytest.raises(ChatMissing):
        await store.update(uuid4(), character_id, _update(0))
