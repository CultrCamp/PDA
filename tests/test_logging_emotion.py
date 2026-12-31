"""Tests for delta-only emotion/personality state logging and no-op suppression (LOG-38)."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from pda_emotion import (
    EmotionDelta,
    EmotionEngine,
    EmotionProposal,
    EmotionRole,
    InMemoryEmotionStore,
    TurnEmotionContext,
)
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace
from pda_logging.testing import MemoryCaptureSink
from pda_memory import PersonalityTraits, RelationshipExpression
from pda_persistence.personality import (
    PERSONALITY_STATE_CHANGE_EVENT,
    emit_personality_state_changed,
    personality_base_delta,
    personality_traits_delta,
)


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
