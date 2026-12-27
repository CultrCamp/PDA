import asyncio
import math
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from pda_emotion import (
    EmotionDelta,
    EmotionEngine,
    EmotionProposal,
    EmotionRole,
    ExpressionHint,
    InMemoryEmotionStore,
    TurnEmotionContext,
)


def test_short_term_delta_is_clamped_to_max_step_and_bounds_then_decays() -> None:
    now = datetime(2026, 12, 22, tzinfo=UTC)
    clock = [now]
    store = InMemoryEmotionStore(clock=lambda: clock[0])
    engine = EmotionEngine(store, clock=lambda: clock[0])
    persona_id = uuid4()

    proposal = EmotionProposal(
        delta=EmotionDelta(
            valence=5,
            arousal=5,
            dominance=-5,
            energy=5,
            affection=5,
            familiarity=5,
        ),
        reason="synthetic-max",
    )
    outcome = asyncio.run(engine.apply(persona_id, uuid4(), proposal))
    assert outcome.applied is True
    assert outcome.snapshot.emotion.valence == 0.25
    assert outcome.snapshot.emotion.arousal == 0.55
    assert outcome.snapshot.emotion.dominance == 0.35
    assert outcome.snapshot.emotion.energy == 0.65
    assert outcome.snapshot.relationship.affection == 0.45
    assert outcome.snapshot.relationship.familiarity == 0.29

    # After a long idle period the short-term state decays toward the baseline.
    clock[0] = now + timedelta(hours=10)
    snapshot = asyncio.run(engine.snapshot(persona_id))
    assert abs(snapshot.emotion.valence) < 0.01
    assert abs(snapshot.emotion.arousal - 0.35) < 0.01
    assert abs(snapshot.emotion.dominance - 0.5) < 0.01
    assert abs(snapshot.emotion.energy - 0.5) < 0.01
    # Relationship state is long-term and does not decay with the mood.
    assert snapshot.relationship.affection == 0.45


def test_relationship_has_separate_step_and_window_limits() -> None:
    now = datetime(2026, 12, 22, tzinfo=UTC)
    clock = [now]
    store = InMemoryEmotionStore(clock=lambda: clock[0])
    engine = EmotionEngine(store, clock=lambda: clock[0])
    persona_id = uuid4()
    proposal = EmotionProposal(
        delta=EmotionDelta(affection=0.5, familiarity=0.5), reason="warm"
    )

    first = asyncio.run(engine.apply(persona_id, uuid4(), proposal, now=now))
    assert first.snapshot.relationship.affection == 0.45
    assert first.snapshot.relationship.familiarity == 0.29

    second = asyncio.run(
        engine.apply(persona_id, uuid4(), proposal, now=now + timedelta(seconds=1))
    )
    assert second.snapshot.relationship.affection == pytest.approx(0.48)
    assert second.snapshot.relationship.familiarity == pytest.approx(0.31)

    third = asyncio.run(
        engine.apply(persona_id, uuid4(), proposal, now=now + timedelta(seconds=2))
    )
    assert third.snapshot.relationship.affection == pytest.approx(0.48)
    assert third.snapshot.relationship.familiarity == pytest.approx(0.31)

    # A new window allows a fresh bounded relationship update.
    later = now + timedelta(seconds=601)
    fourth = asyncio.run(engine.apply(persona_id, uuid4(), proposal, now=later))
    assert fourth.snapshot.relationship.affection == pytest.approx(0.53)
    assert fourth.snapshot.relationship.familiarity == pytest.approx(0.35)


def test_expression_hints_are_validated_against_allowed_mapping() -> None:
    now = datetime(2026, 12, 22, tzinfo=UTC)
    store = InMemoryEmotionStore(clock=lambda: now)
    engine = EmotionEngine(store, clock=lambda: now)
    persona_id = uuid4()

    valid = EmotionProposal(
        delta=EmotionDelta(valence=0.2),
        expression=ExpressionHint(
            expression="amused",
            motion="listening",
            gaze="up",
            idle="attentive",
            voice_style="whisper",
        ),
        reason="hint",
    )
    plan = asyncio.run(
        engine.apply(persona_id, uuid4(), valid, now=now)
    ).snapshot.expression
    assert plan.expression == "amused"
    assert plan.motion == "listening"
    assert plan.gaze.x == 0.0 and plan.gaze.y == 0.35
    assert plan.idle == "attentive"
    assert plan.voice_style == "whisper"

    invalid = EmotionProposal(
        delta=EmotionDelta(valence=0.2),
        expression=ExpressionHint(
            expression="furious",
            motion="backflip",
            gaze="nowhere",
            idle="zoom",
            voice_style="shout",
        ),
        reason="invalid-hint",
    )
    fallback = asyncio.run(
        engine.apply(persona_id, uuid4(), invalid, now=now + timedelta(seconds=1))
    ).snapshot.expression
    assert fallback.expression in {
        "neutral",
        "happy",
        "focused",
        "amused",
        "sleepy",
        "shy",
        "surprised",
        "smug",
    }
    assert fallback.motion == "idle"
    assert fallback.gaze.x == 0.0 and fallback.gaze.y == 0.0
    assert fallback.idle in {"calm", "attentive", "relaxed"}
    assert fallback.voice_style in {
        "normal",
        "happy",
        "sad",
        "angry",
        "whisper",
        "toneup",
        "tonedown",
    }


def test_emotion_role_only_proposes_bounded_deltas_and_absence_is_neutral() -> None:
    role = EmotionRole()
    positive = role.propose(TurnEmotionContext(user_text="정말 고마워! 좋아"))
    assert positive.delta.valence <= 0.20
    assert positive.delta.affection <= 0.03
    assert positive.expression is not None
    assert positive.expression.voice_style == "happy"

    empty = role.propose(TurnEmotionContext(user_text=""))
    assert empty.delta == EmotionDelta()
    assert empty.expression is None
    assert empty.reason == "no_event"

    work = role.propose(TurnEmotionContext(user_text="업무 보고서 정리 작업"))
    assert work.expression is not None
    assert work.expression.expression == "focused"
    assert work.expression.voice_style == "normal"
    assert abs(work.delta.valence) <= 0.10


def test_neutral_calibration_uses_same_validation_without_resetting_state() -> None:
    now = datetime(2026, 12, 22, tzinfo=UTC)
    store = InMemoryEmotionStore(clock=lambda: now)
    engine = EmotionEngine(store, clock=lambda: now)
    persona_id = uuid4()
    first = EmotionProposal(
        delta=EmotionDelta(valence=0.2, arousal=0.1, affection=0.03),
        expression=ExpressionHint(expression="happy", voice_style="happy"),
        reason="chat",
    )
    asyncio.run(engine.apply(persona_id, uuid4(), first, now=now))

    calibration = EmotionProposal(
        delta=EmotionDelta(valence=10, affection=10, dominance=0.05),
        expression=ExpressionHint(expression="amused"),
        reason="neutral-calibration",
    )
    event_id = uuid4()
    outcome = asyncio.run(
        engine.apply(
            persona_id,
            event_id,
            calibration,
            source="neutral_calibration",
            now=now + timedelta(seconds=1),
        )
    )
    assert outcome.applied is True
    assert outcome.snapshot.emotion.valence == pytest.approx(0.45, abs=1e-3)
    assert outcome.snapshot.relationship.affection == pytest.approx(0.48)
    assert outcome.snapshot.emotion.arousal > 0.4
    assert outcome.snapshot.relationship.familiarity == pytest.approx(0.25)
    assert outcome.snapshot.expression.expression == "amused"

    # Replaying the same typed proposal is idempotent.
    duplicate = asyncio.run(
        engine.apply(
            persona_id,
            event_id,
            calibration,
            source="neutral_calibration",
            now=now + timedelta(seconds=2),
        )
    )
    assert duplicate.applied is False
    assert duplicate.reason == "duplicate"
    history = asyncio.run(engine.history(persona_id))
    assert [record.source for record in history] == [
        "neutral_calibration",
        "emotion_role",
    ]


def test_single_active_engine_owner_fences_workers_and_restores_state_after_restart() -> (
    None
):
    now = datetime(2026, 12, 22, tzinfo=UTC)
    clock = [now]
    store = InMemoryEmotionStore(clock=lambda: clock[0])
    persona_id = uuid4()
    first_engine = EmotionEngine(store, instance_id=uuid4(), clock=lambda: clock[0])
    second_engine = EmotionEngine(store, instance_id=uuid4(), clock=lambda: clock[0])

    proposal = EmotionProposal(delta=EmotionDelta(valence=0.2), reason="event")
    first = asyncio.run(first_engine.apply(persona_id, uuid4(), proposal, now=clock[0]))
    assert first.applied is True
    assert first.snapshot.emotion.valence == 0.2

    # A second live engine is not the owner while the first lease is valid.
    blocked = asyncio.run(
        second_engine.apply(
            persona_id, uuid4(), proposal, now=clock[0] + timedelta(seconds=1)
        )
    )
    assert blocked.applied is False
    assert blocked.reason == "not_owner"
    assert blocked.snapshot.emotion.valence < 0.2

    # After lease expiry the restarted engine takes over with a new epoch and
    # continues from the persisted state instead of applying twice.
    clock[0] = now + timedelta(seconds=30)
    taken_over = asyncio.run(
        second_engine.apply(persona_id, uuid4(), proposal, now=clock[0])
    )
    assert taken_over.applied is True
    assert abs(taken_over.snapshot.emotion.valence - 0.4) < 0.01
    events = asyncio.run(second_engine.history(persona_id))
    assert len(events) == 2
    assert events[0].owner_epoch == 2
    assert events[1].owner_epoch == 1

    # A fresh engine after restart restores the persisted snapshot.
    restarted = EmotionEngine(
        InMemoryEmotionStore(clock=lambda: clock[0]), instance_id=uuid4()
    )
    assert restarted is not None
    restored = asyncio.run(second_engine.snapshot(persona_id))
    assert abs(restored.emotion.valence - 0.4) < 0.01


def test_temporary_event_does_not_persist_state_or_history() -> None:
    now = datetime(2026, 12, 22, tzinfo=UTC)
    store = InMemoryEmotionStore(clock=lambda: now)
    engine = EmotionEngine(store, clock=lambda: now)
    persona_id = uuid4()
    proposal = EmotionProposal(delta=EmotionDelta(valence=0.2), reason="temporary")

    outcome = asyncio.run(
        engine.apply(persona_id, uuid4(), proposal, temporary=True, now=now)
    )
    assert outcome.reason == "temporary"
    assert outcome.applied is False
    assert outcome.snapshot.emotion.valence == 0.2
    assert asyncio.run(engine.history(persona_id)) == []
    assert asyncio.run(engine.snapshot(persona_id)).emotion.valence == 0.0


def test_expression_intensity_setting_defaults_and_clamps() -> None:
    owner_id = uuid4()
    store = InMemoryEmotionStore()
    engine = EmotionEngine(store)

    assert asyncio.run(engine.get_expression_intensity(owner_id)) == 0.7
    assert asyncio.run(engine.set_expression_intensity(owner_id, 0.4)) == 0.4
    assert asyncio.run(engine.get_expression_intensity(owner_id)) == 0.4
    assert asyncio.run(engine.set_expression_intensity(owner_id, 5)) == 1.0
    assert asyncio.run(engine.set_expression_intensity(owner_id, -1)) == 0.0


def test_expression_intensity_helper_clamps_and_rejects_non_finite() -> None:
    from pda_emotion.engine import clamp_expression_intensity

    assert clamp_expression_intensity(0.4) == 0.4
    assert clamp_expression_intensity(5) == 1.0
    assert clamp_expression_intensity(-1) == 0.0
    for bad in (math.nan, math.inf, -math.inf):
        with pytest.raises(ValueError, match="expression intensity must be finite"):
            clamp_expression_intensity(bad)


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_expression_intensity_setting_rejects_non_finite_values(bad: float) -> None:
    owner_id = uuid4()
    store = InMemoryEmotionStore()
    engine = EmotionEngine(store)
    assert asyncio.run(engine.set_expression_intensity(owner_id, 0.4)) == 0.4

    with pytest.raises(ValueError, match="finite"):
        asyncio.run(store.set_expression_intensity(owner_id, bad))
    with pytest.raises(ValueError, match="finite"):
        asyncio.run(engine.set_expression_intensity(owner_id, bad))
    assert asyncio.run(engine.get_expression_intensity(owner_id)) == 0.4
