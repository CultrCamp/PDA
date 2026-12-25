"""Contract tests for the canonical emotion mapping (CSI-03)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic import ValidationError

from pda_emotion import (
    EmotionSnapshot,
    EmotionState,
    ExpressionPlan,
    GazeTarget,
    RelationshipState,
    canonical_emotion,
)
from pda_emotion.canonical import (
    CANONICAL_EMOTION_LABELS,
    EMOTION_REGISTRY_VERSION,
    CanonicalEmotion,
)

NOW = datetime(2026, 12, 25, tzinfo=UTC)


def _snapshot(
    expression: str = "neutral",
    *,
    valence: float = 0.0,
    arousal: float = 0.35,
    dominance: float = 0.5,
    energy: float = 0.5,
    affection: float = 0.4,
    familiarity: float = 0.25,
    intensity: float = 0.7,
) -> EmotionSnapshot:
    return EmotionSnapshot(
        persona_id=uuid4(),
        emotion=EmotionState(
            valence=valence,
            arousal=arousal,
            dominance=dominance,
            energy=energy,
        ),
        relationship=RelationshipState(affection=affection, familiarity=familiarity),
        expression=ExpressionPlan(
            expression=expression,
            intensity=intensity,
            motion="idle",
            gaze=GazeTarget(x=0.0, y=0.0),
            idle="calm",
            voice_style="normal",
        ),
        version=1,
        updated_at=NOW,
    )


def test_registry_exposes_twenty_canonical_labels_and_version() -> None:
    assert EMOTION_REGISTRY_VERSION == "1.0"
    assert len(CANONICAL_EMOTION_LABELS) == 20
    assert len(set(CANONICAL_EMOTION_LABELS)) == 20
    assert CANONICAL_EMOTION_LABELS == (
        "neutral",
        "joy",
        "sadness",
        "anger",
        "fear",
        "surprise",
        "disgust",
        "affection",
        "relief",
        "embarrassment",
        "curiosity",
        "amusement",
        "gratitude",
        "concern",
        "anticipation",
        "calm",
        "pride",
        "shyness",
        "focus",
        "sleepiness",
    )


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("neutral", "neutral"),
        ("happy", "joy"),
        ("focused", "focus"),
        ("amused", "amusement"),
        ("sleepy", "sleepiness"),
        ("shy", "shyness"),
        ("surprised", "surprise"),
        ("smug", "pride"),
    ],
)
def test_expression_maps_to_primary_emotion(expression: str, expected: str) -> None:
    canonical = canonical_emotion(_snapshot(expression))
    assert canonical.primary == expected
    assert canonical.registry_version == "1.0"


def test_unknown_expression_falls_back_to_neutral() -> None:
    canonical = canonical_emotion(_snapshot("not-an-expression"))
    assert canonical.primary == "neutral"


@pytest.mark.parametrize(
    ("expression", "kwargs", "expected"),
    [
        ("neutral", {"valence": -0.6, "arousal": 0.8}, "fear"),
        (
            "neutral",
            {"valence": -0.5, "arousal": 0.3, "affection": 0.6},
            "concern",
        ),
        (
            "neutral",
            {"valence": -0.5, "arousal": 0.3, "affection": 0.3},
            "sadness",
        ),
        ("happy", {"valence": 0.5, "affection": 0.6}, "affection"),
        (
            "focused",
            {"valence": 0.5, "affection": 0.3},
            "relief",
        ),
        ("neutral", {"valence": 0.5, "affection": 0.3}, "joy"),
        ("neutral", {"valence": 0.0, "arousal": 0.8}, "anticipation"),
        ("neutral", {"valence": 0.0, "arousal": 0.2}, None),
    ],
)
def test_secondary_emotion_follows_ordered_rules(
    expression: str, kwargs: dict[str, float], expected: str | None
) -> None:
    canonical = canonical_emotion(_snapshot(expression, **kwargs))
    assert canonical.secondary == expected


def test_secondary_matching_primary_is_dropped() -> None:
    canonical = canonical_emotion(_snapshot("happy", valence=0.5))
    assert canonical.primary == "joy"
    assert canonical.secondary is None


def test_canonical_emotion_is_deterministic_and_does_not_mutate_snapshot() -> None:
    snapshot = _snapshot(
        "amused",
        valence=0.123456,
        arousal=0.456789,
        dominance=0.987654,
        intensity=0.111111,
    )
    before = snapshot.model_dump()

    first = canonical_emotion(snapshot)
    second = canonical_emotion(snapshot)

    assert first == second
    assert snapshot.model_dump() == before
    assert first.valence == 0.1235
    assert first.arousal == 0.4568
    assert first.dominance == 0.9877
    assert first.intensity == 0.1111


def test_canonical_emotion_rejects_invalid_ranges_and_extra_fields() -> None:
    with pytest.raises(ValidationError):
        CanonicalEmotion(
            primary="joy",
            intensity=1.5,
            valence=0.0,
            arousal=0.5,
            dominance=0.5,
        )
    with pytest.raises(ValidationError):
        CanonicalEmotion.model_validate(
            cast(
                Any,
                {
                    "primary": "joy",
                    "intensity": 0.5,
                    "valence": 0.0,
                    "arousal": 0.5,
                    "dominance": 0.5,
                    "extra_field": "nope",
                },
            )
        )
    with pytest.raises(ValidationError):
        CanonicalEmotion(
            primary="joy",
            intensity=0.5,
            valence=float("nan"),
            arousal=0.5,
            dominance=0.5,
        )
