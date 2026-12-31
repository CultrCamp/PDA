"""Tests for delta-only emotion/personality state logging and no-op suppression (LOG-38)."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import insert

from pda_emotion import (
    EmotionDelta,
    EmotionEngine,
    EmotionProposal,
    EmotionRole,
    InMemoryEmotionStore,
    TurnEmotionContext,
)
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace, trace_scope
from pda_logging.testing import MemoryCaptureSink, make_trace
from pda_memory import (
    InMemoryPersonalityStore,
    PersonalityConflict,
    PersonalityEngine,
    PersonalityExperienceContext,
    PersonalityProposal,
    PersonalityTraits,
    RelationshipDelta,
    RelationshipExpression,
)
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.personality import (
    PERSONALITY_STATE_CHANGE_EVENT,
    PostgresPersonalityStore,
    emit_personality_apply_skipped,
    emit_personality_state_changed,
    personality_base_delta,
    personality_traits_delta,
)
from pda_persistence.postgres import PostgresChat
from pda_persistence.schema import (
    character_bundle,
    owner,
    persona,
    persona_traits,
)
from pda_persistence.settings import ChatCipher


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    clear_trace()
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)
    clear_trace()


def _configure(level: str) -> tuple[io.StringIO, MemoryCaptureSink]:
    stream = io.StringIO()
    sink = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(level=level, stream=stream, extra_sinks=(sink,))
    )
    return stream, sink


def test_state_change_emits_delta_only_info_event() -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    store = InMemoryEmotionStore(clock=lambda: now)
    engine = EmotionEngine(store, clock=lambda: now)
    persona_id = uuid4()
    stream, sink = _configure("info")

    proposal = EmotionProposal(
        delta=EmotionDelta(valence=0.2, affection=0.03),
        reason="synthetic-reason-not-for-log",
    )
    outcome = asyncio.run(engine.apply(persona_id, uuid4(), proposal, now=now))

    assert outcome.applied is True
    events = sink.find(component="emotion")
    assert len(events) == 1
    event = events[0]
    assert event.level.value == "info"
    assert event.event == "emotion.state.changed"
    assert event.outcome == "ok"
    assert event.reason is None
    fields = event.fields
    assert fields["previous_values"] == {"valence": 0.0, "affection": 0.4}
    assert fields["new_values"] == {"valence": 0.2, "affection": 0.43}
    assert set(fields["previous_values"]) == set(fields["new_values"]) == {
        "valence",
        "affection",
    }
    assert fields["changed_field_count"] == 2
    assert fields["trigger"] == "emotion_role"
    assert fields["state_version"] == 1
    assert fields["commit_boundary"] == "turn_commit"
    assert "emotion.state.changed" in stream.getvalue()
    assert "synthetic-reason-not-for-log" not in stream.getvalue()


def test_noop_transition_is_suppressed_at_info_and_visible_at_debug() -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    store = InMemoryEmotionStore(clock=lambda: now)
    engine = EmotionEngine(store, clock=lambda: now)
    persona_id = uuid4()

    _, info_sink = _configure("info")
    first = asyncio.run(
        engine.apply(persona_id, uuid4(), EmotionProposal(), now=now)
    )
    assert first.applied is True
    assert info_sink.find(component="emotion") == []
    assert info_sink.find(level="info") == []

    _, debug_sink = _configure("debug")
    second = asyncio.run(
        engine.apply(persona_id, uuid4(), EmotionProposal(), now=now)
    )
    assert second.applied is True
    debug_events = debug_sink.find(component="emotion", level="debug")
    assert len(debug_events) == 1
    event = debug_events[0]
    assert event.event == "emotion.state.changed"
    assert event.outcome == "noop"
    assert event.reason == "no_state_change"
    assert event.fields["changed_field_count"] == 0
    assert event.fields["previous_values"] == {}
    assert event.fields["new_values"] == {}
    assert event.fields["trigger"] == "emotion_role"
    assert event.fields["state_version"] == 2
    assert event.fields["commit_boundary"] == "turn_commit"
    assert debug_sink.find(component="emotion", level="info") == []


def test_raw_conversation_memory_and_suggestion_text_never_logged() -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    store = InMemoryEmotionStore(clock=lambda: now)
    engine = EmotionEngine(store, clock=lambda: now)
    persona_id = uuid4()
    stream, sink = _configure("info")

    conversation_raw = "SYNTHETIC_CONVERSATION_RAW_525_ALPHA"
    memory_raw = "SYNTHETIC_MEMORY_RAW_525_BETA"
    suggestion_raw = "SYNTHETIC_SUGGESTION_RAW_525_GAMMA"

    role_proposal = EmotionRole().propose(
        TurnEmotionContext(
            user_text=f"{conversation_raw} 고마워",
            assistant_text=memory_raw,
        )
    )
    asyncio.run(engine.apply(persona_id, uuid4(), role_proposal, now=now))
    asyncio.run(
        engine.apply(
            persona_id,
            uuid4(),
            EmotionProposal(
                delta=EmotionDelta(valence=0.05),
                reason=suggestion_raw,
            ),
            now=now,
        )
    )

    captured = json.dumps(sink.dicts, ensure_ascii=False)
    output = stream.getvalue()
    for sentinel in (conversation_raw, memory_raw, suggestion_raw):
        assert sentinel not in captured
        assert sentinel not in output
    assert len(sink.find(component="emotion")) == 2


def test_temporary_apply_does_not_emit_state_change_events() -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    store = InMemoryEmotionStore(clock=lambda: now)
    engine = EmotionEngine(store, clock=lambda: now)
    _, sink = _configure("debug")

    outcome = asyncio.run(
        engine.apply(
            uuid4(),
            uuid4(),
            EmotionProposal(delta=EmotionDelta(valence=0.1)),
            temporary=True,
            now=now,
        )
    )

    assert outcome.applied is False
    assert outcome.reason == "temporary"
    assert sink.find(component="emotion") == []


def test_personality_state_change_emits_delta_only_info_event() -> None:
    previous = PersonalityTraits(
        tone_tags=("warm",),
        tastes=("재즈",),
        habits=("아침 산책",),
        relationship=RelationshipExpression(warmth=0.5, playfulness=0.3, formality=0.5),
    )
    current = PersonalityTraits(
        tone_tags=("warm", "calm"),
        tastes=("재즈",),
        habits=("아침 산책", "저녁 독서"),
        relationship=RelationshipExpression(warmth=0.58, playfulness=0.3, formality=0.4),
    )
    stream, sink = _configure("info")

    previous_values, new_values = personality_traits_delta(previous, current)
    assert set(previous_values) == set(new_values) == {
        "tone_tags",
        "habits",
        "warmth",
        "formality",
    }
    assert previous_values["warmth"] == 0.5
    assert new_values["warmth"] == 0.58
    assert previous_values["formality"] == 0.5
    assert new_values["formality"] == 0.4
    assert previous_values["tone_tags"] == {"changed": True, "count": 1}
    assert new_values["tone_tags"] == {
        "changed": True,
        "count": 2,
        "count_delta": 1,
    }
    assert "tastes" not in previous_values

    emit_personality_state_changed(
        previous_values,
        new_values,
        trigger="user_edit",
        state_version=2,
    )

    events = sink.find(component="personality")
    assert len(events) == 1
    event = events[0]
    assert event.level.value == "info"
    assert event.event == PERSONALITY_STATE_CHANGE_EVENT
    assert event.outcome == "ok"
    assert event.reason is None
    fields = event.fields
    assert fields["previous_values"] == previous_values
    assert fields["new_values"] == new_values
    assert fields["changed_field_count"] == 4
    assert fields["trigger"] == "user_edit"
    assert fields["state_version"] == 2
    assert fields["commit_boundary"] == "transaction_commit"
    assert "personality.state.changed" in stream.getvalue()


def test_personality_noop_is_suppressed_at_info_and_visible_at_debug() -> None:
    traits = PersonalityTraits(tone_tags=("warm",), tastes=("재즈",))
    previous_values, new_values = personality_traits_delta(traits, traits)
    assert previous_values == {}
    assert new_values == {}

    _, info_sink = _configure("info")
    emit_personality_state_changed(
        previous_values,
        new_values,
        trigger="user_edit",
        state_version=3,
    )
    assert info_sink.find(component="personality") == []
    assert info_sink.find(level="info") == []

    _, debug_sink = _configure("debug")
    emit_personality_state_changed(
        previous_values,
        new_values,
        trigger="user_edit",
        state_version=4,
    )
    debug_events = debug_sink.find(component="personality", level="debug")
    assert len(debug_events) == 1
    event = debug_events[0]
    assert event.event == PERSONALITY_STATE_CHANGE_EVENT
    assert event.outcome == "noop"
    assert event.reason == "no_state_change"
    assert event.fields["changed_field_count"] == 0
    assert event.fields["previous_values"] == {}
    assert event.fields["new_values"] == {}
    assert event.fields["trigger"] == "user_edit"
    assert event.fields["state_version"] == 4
    assert event.fields["commit_boundary"] == "transaction_commit"
    assert debug_sink.find(component="personality", level="info") == []


def test_personality_raw_prompt_and_trait_text_never_logged() -> None:
    raw_tone = "SYNTHETIC_TONE_RAW_525_ALPHA"
    raw_prompt = "SYNTHETIC_SYSTEM_PROMPT_RAW_525_BETA"
    raw_tag = "SYNTHETIC_TONE_TAG_RAW_525_GAMMA"
    raw_taste = "SYNTHETIC_TASTE_RAW_525_DELTA"
    raw_habit = "SYNTHETIC_HABIT_RAW_525_EPSILON"
    stream, sink = _configure("info")

    previous_traits = PersonalityTraits(
        tone_tags=(raw_tag,), tastes=(raw_taste,), habits=()
    )
    current_traits = PersonalityTraits(
        tone_tags=(raw_tag,), tastes=(raw_taste,), habits=(raw_habit,)
    )
    traits_previous, traits_new = personality_traits_delta(
        previous_traits, current_traits
    )
    emit_personality_state_changed(
        traits_previous,
        traits_new,
        trigger="experience",
        state_version=2,
    )

    base_previous, base_new = personality_base_delta(
        raw_tone, raw_prompt, raw_tone + "_v2", raw_prompt + "_v2"
    )
    emit_personality_state_changed(
        base_previous,
        base_new,
        trigger="user_edit",
        state_version=3,
    )

    captured = json.dumps(sink.dicts, ensure_ascii=False)
    output = stream.getvalue()
    for sentinel in (raw_tone, raw_prompt, raw_tag, raw_taste, raw_habit):
        assert sentinel not in captured
        assert sentinel not in output
    assert len(sink.find(component="personality")) == 2
    assert base_previous["tone"] == {"changed": True, "length": len(raw_tone)}
    assert base_new["tone"] == {
        "changed": True,
        "length": len(raw_tone + "_v2"),
        "length_delta": 3,
    }
    assert base_previous["system_prompt"] == {
        "changed": True,
        "length": len(raw_prompt),
    }
    assert base_new["system_prompt"] == {
        "changed": True,
        "length": len(raw_prompt + "_v2"),
        "length_delta": 3,
    }


def test_personality_temporary_change_is_not_logged() -> None:
    previous = PersonalityTraits(
        relationship=RelationshipExpression(warmth=0.5, playfulness=0.3, formality=0.5)
    )
    current = PersonalityTraits(
        relationship=RelationshipExpression(warmth=0.58, playfulness=0.3, formality=0.5)
    )
    previous_values, new_values = personality_traits_delta(previous, current)
    assert previous_values == {"warmth": 0.5}
    assert new_values == {"warmth": 0.58}

    _, sink = _configure("debug")
    emit_personality_state_changed(
        previous_values,
        new_values,
        trigger="experience",
        state_version=2,
        temporary=True,
    )
    assert sink.find(component="personality") == []


def test_emotion_apply_skip_events_for_duplicate_and_owner_denied_without_raw_reason() -> (
    None
):
    now = datetime(2026, 12, 31, tzinfo=UTC)
    store = InMemoryEmotionStore(clock=lambda: now)
    first_engine = EmotionEngine(store, instance_id=uuid4(), clock=lambda: now)
    second_engine = EmotionEngine(store, instance_id=uuid4(), clock=lambda: now)
    persona_id = uuid4()
    raw_reason = "SYNTHETIC_EMOTION_REASON_276"
    stream, sink = _configure("info")
    proposal = EmotionProposal(delta=EmotionDelta(valence=0.1), reason=raw_reason)
    event_id = uuid4()

    applied = asyncio.run(first_engine.apply(persona_id, event_id, proposal, now=now))
    assert applied.applied is True
    sink.clear()

    duplicate = asyncio.run(
        first_engine.apply(persona_id, event_id, proposal, now=now)
    )
    assert duplicate.applied is False
    assert duplicate.reason == "duplicate"
    duplicate_events = sink.find(event="emotion.apply.skipped")
    assert len(duplicate_events) == 1
    duplicate_event = duplicate_events[0]
    assert duplicate_event.component == "emotion"
    assert duplicate_event.outcome == "skipped"
    assert duplicate_event.reason == "duplicate"
    assert duplicate_event.fields["reason"] == "duplicate"
    assert duplicate_event.fields["trigger"] == "emotion_role"
    assert duplicate_event.fields["clamped"] is False
    assert duplicate_event.fields["state_version"] == 1
    assert duplicate_event.fields["commit_boundary"] == "turn_commit"

    sink.clear()
    blocked = asyncio.run(second_engine.apply(persona_id, uuid4(), proposal, now=now))
    assert blocked.applied is False
    assert blocked.reason == "not_owner"
    denied_events = sink.find(event="emotion.apply.skipped")
    assert len(denied_events) == 1
    denied_event = denied_events[0]
    assert denied_event.outcome == "denied"
    assert denied_event.reason == "not_owner"
    assert denied_event.fields["reason"] == "not_owner"

    serialized = json.dumps(sink.dicts, ensure_ascii=False)
    output = stream.getvalue()
    assert raw_reason not in serialized
    assert raw_reason not in output


def test_emotion_temporary_no_change_and_clamped_events() -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    store = InMemoryEmotionStore(clock=lambda: now)
    engine = EmotionEngine(store, clock=lambda: now)
    persona_id = uuid4()
    trace = make_trace(trace_id="trace-emotion-276", span_id="span-emotion-276")
    stream, sink = _configure("trace")

    with trace_scope(trace):
        temporary = asyncio.run(
            engine.apply(
                persona_id,
                uuid4(),
                EmotionProposal(
                    delta=EmotionDelta(valence=0.1),
                    reason="TEMP_RAW_276",
                ),
                temporary=True,
                now=now,
            )
        )
        assert temporary.applied is False
        assert temporary.reason == "temporary"
        no_change = asyncio.run(
            engine.apply(persona_id, uuid4(), EmotionProposal(), now=now)
        )
        assert no_change.applied is True
        clamped = asyncio.run(
            engine.apply(
                persona_id,
                uuid4(),
                EmotionProposal(
                    delta=EmotionDelta(valence=10),
                    reason="CLAMP_RAW_276",
                ),
                now=now,
            )
        )
        assert clamped.applied is True

    temporary_events = [
        event
        for event in sink.find(event="emotion.apply.skipped")
        if event.fields["reason"] == "temporary"
    ]
    assert len(temporary_events) == 1
    assert temporary_events[0].outcome == "skipped"
    assert temporary_events[0].trace == {}

    no_change_events = [
        event
        for event in sink.find(event="emotion.apply.skipped")
        if event.fields["reason"] == "no_change"
    ]
    assert len(no_change_events) == 1
    assert no_change_events[0].outcome == "skipped"
    assert no_change_events[0].trace is not None
    assert no_change_events[0].trace["trace_id"] == trace.trace_id

    changed = [
        event
        for event in sink.find(event="emotion.state.changed")
        if event.fields.get("clamped") is True
    ]
    assert len(changed) == 1
    assert changed[0].outcome == "ok"
    assert changed[0].fields["clamped"] is True
    assert len(sink.find(event="emotion.state.changed")) == 2

    serialized = json.dumps(sink.dicts, ensure_ascii=False)
    output = stream.getvalue()
    for secret in ("TEMP_RAW_276", "CLAMP_RAW_276"):
        assert secret not in serialized
        assert secret not in output


def test_personality_skip_events_cover_duplicate_clamped_temporary_and_persistence_reasons() -> (
    None
):
    now = datetime(2026, 12, 31, tzinfo=UTC)
    raw_user = "SYNTHETIC_USER_TEXT_276"
    raw_reason = "SYNTHETIC_PERSONALITY_REASON_276"
    raw_tag = "SYNTHETIC_TAG_276"
    trace = make_trace(
        trace_id="trace-personality-276", span_id="span-personality-276"
    )
    stream, sink = _configure("trace")
    store = InMemoryPersonalityStore(clock=lambda: now)
    engine = PersonalityEngine(store, clock=lambda: now)
    owner_id, character_id = uuid4(), uuid4()
    context = PersonalityExperienceContext(
        turn_id=uuid4(), conversation_id=uuid4(), user_text=raw_user
    )
    proposal = PersonalityProposal(
        tone_tags_add=(raw_tag,),
        relationship_delta=RelationshipDelta(warmth=0.05),
        reason=raw_reason,
    )
    event_id = uuid4()

    async def exercise() -> None:
        with trace_scope(trace):
            first = await engine.experience(
                owner_id,
                character_id,
                event_id,
                proposal,
                context=context,
                now=now,
            )
            assert first.applied is True
            duplicate = await engine.experience(
                owner_id,
                character_id,
                event_id,
                proposal,
                context=context,
                now=now,
            )
            assert duplicate.applied is False
            assert duplicate.reason == "duplicate"
            clamped = await engine.experience(
                owner_id,
                character_id,
                uuid4(),
                PersonalityProposal(
                    relationship_delta=RelationshipDelta(warmth=0.2),
                    reason=raw_reason,
                ),
                context=context,
                now=now,
            )
            assert clamped.applied is True
            assert clamped.reason == "clamped"
            temporary = await engine.experience(
                owner_id,
                character_id,
                uuid4(),
                proposal,
                context=PersonalityExperienceContext(
                    turn_id=uuid4(),
                    conversation_id=uuid4(),
                    user_text=raw_user,
                    temporary=True,
                ),
                now=now,
            )
            assert temporary.applied is False

    asyncio.run(exercise())
    skipped = sink.find(event="personality.apply.skipped")
    assert [event.fields["reason"] for event in skipped] == [
        "duplicate",
        "clamped",
        "temporary",
    ]
    duplicate_event, clamped_event, temporary_event = skipped
    assert duplicate_event.outcome == "skipped"
    assert duplicate_event.fields["trigger"] == "experience"
    assert duplicate_event.fields["clamped"] is False
    assert duplicate_event.trace is not None
    assert duplicate_event.trace["trace_id"] == trace.trace_id
    assert clamped_event.outcome == "clamped"
    assert clamped_event.fields["clamped"] is True
    assert clamped_event.fields["state_version"] == 3
    assert temporary_event.outcome == "skipped"
    assert temporary_event.trace == {}

    emit_personality_apply_skipped(
        reason="not_owner", trigger="experience", state_version=0
    )
    emit_personality_apply_skipped(
        reason="character_missing", trigger="experience", state_version=0
    )
    emit_personality_apply_skipped(
        reason="persona_missing", trigger="experience", state_version=0
    )
    persisted = sink.find(event="personality.apply.skipped")[3:]
    assert [event.fields["reason"] for event in persisted] == [
        "not_owner",
        "character_missing",
        "persona_missing",
    ]
    assert persisted[0].outcome == "denied"
    assert persisted[1].outcome == "failed"
    assert persisted[2].outcome == "failed"

    serialized = json.dumps(sink.dicts, ensure_ascii=False)
    output = stream.getvalue()
    for secret in (raw_user, raw_reason, raw_tag):
        assert secret not in serialized
        assert secret not in output


def test_personality_read_paths_emit_no_skip_and_duplicate_emits_once(
    postgres_dsn: str,
) -> None:
    now = datetime(2026, 12, 31, tzinfo=UTC)
    _stream, sink = _configure("info")

    async def exercise() -> None:
        url = postgres_dsn
        assert await apply_migrations(url, Path("migrations")) != []
        owner_id, persona_id, character_id = uuid4(), uuid4(), uuid4()
        db_engine = create_engine(
            url, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        sessions = create_sessionmaker(db_engine)
        try:
            async with sessions() as session, session.begin():
                await session.execute(insert(owner).values(id=owner_id))
                await session.execute(
                    insert(persona).values(
                        id=persona_id,
                        owner_id=owner_id,
                        name="Main",
                        core_version=1,
                    )
                )
                await session.execute(
                    insert(persona_traits).values(
                        persona_id=persona_id, tone="concise"
                    )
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

            cipher = ChatCipher({1: b"x" * 32}, 1)
            chat = PostgresChat(sessions, cipher)
            store = PostgresPersonalityStore(sessions, chat, clock=lambda: now)
            engine = PersonalityEngine(store, clock=lambda: now)

            missing_character = uuid4()
            for read in (
                lambda: store.current(owner_id, missing_character),
                lambda: store.history(owner_id, missing_character),
                lambda: store.version(owner_id, missing_character, 1),
                lambda: store.base_history(owner_id, missing_character),
                lambda: store.calibrations(owner_id, missing_character),
                lambda: engine.current(owner_id, missing_character),
                lambda: engine.history(owner_id, missing_character),
                lambda: engine.base_history(owner_id, missing_character),
            ):
                with pytest.raises(PersonalityConflict):
                    await read()
            assert sink.find(event="personality.apply.skipped") == []

            context = PersonalityExperienceContext(
                turn_id=uuid4(),
                conversation_id=uuid4(),
                user_text="고마워!",
                assistant_text="천만에요.",
            )
            event_id = uuid4()
            proposal = PersonalityProposal(
                tone_tags_add=("warm",),
                relationship_delta=RelationshipDelta(warmth=0.05),
            )
            applied = await engine.experience(
                owner_id,
                character_id,
                event_id,
                proposal,
                context=context,
                now=now,
            )
            assert applied.applied is True
            sink.clear()

            duplicate = await engine.experience(
                owner_id,
                character_id,
                event_id,
                proposal,
                context=context,
                now=now,
            )
            assert duplicate.applied is False
            assert duplicate.reason == "duplicate"
            skipped = sink.find(event="personality.apply.skipped")
            assert len(skipped) == 1
            assert skipped[0].fields["reason"] == "duplicate"
            assert skipped[0].outcome == "skipped"
            assert skipped[0].fields["trigger"] == "experience"
        finally:
            await db_engine.dispose()

    asyncio.run(exercise())
