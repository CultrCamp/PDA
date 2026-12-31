"""Deterministic speech director: validates proposals and builds SpeechIR (CSI-03)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, cast
from uuid import UUID, uuid4

from pda_emotion.canonical import (
    CANONICAL_EMOTION_LABELS,
    CanonicalEmotion,
    CanonicalEmotionLabel,
)
from pda_speech.ir import (
    INTENT_LABELS,
    SITUATION_LABELS,
    Delivery,
    IntentLabel,
    PauseSegment,
    Segment,
    SegmentEmotion,
    SituationLabel,
    SpeechIR,
    SpeechPlan,
    SpeechSegment,
    VocalizationSegment,
)
from pda_speech.profile import CharacterSpeechProfile, VocalizationEvent
from pda_speech.registry import MAPPING_VERSION, default_profile
from pda_speech.text import split_speech_segments, validate_speech_text

_KNOWN_PROPOSAL_KEYS = frozenset({"intent", "emotion_label", "vad", "segment_hints"})
_VAD_KEYS = ("valence", "arousal", "dominance")

SITUATION_VOCALIZATION_ALLOWLIST: dict[
    SituationLabel, tuple[VocalizationEvent, ...]
] = {
    "normal": ("laughter", "giggle", "sigh", "hesitation", "dramatic_pause"),
    "celebration": ("laughter", "giggle", "dramatic_pause"),
    "warning": (),
    "sensitive": (),
}

_VOCALIZATION_HABIT_FIELD: dict[VocalizationEvent, str] = {
    "laughter": "laughter",
    "giggle": "laughter",
    "sigh": "sigh",
    "hesitation": "nonverbal_hesitation",
    "dramatic_pause": "dramatic_pauses",
}

_VOCALIZATION_EMOTIONS: dict[VocalizationEvent, frozenset[CanonicalEmotionLabel]] = {
    "laughter": frozenset({"joy", "amusement", "pride", "gratitude", "relief"}),
    "giggle": frozenset({"amusement", "shyness", "affection"}),
    "sigh": frozenset(
        {
            "sadness",
            "concern",
            "fear",
            "anger",
            "sleepiness",
            "relief",
            "embarrassment",
        }
    ),
    "hesitation": frozenset(
        {
            "fear",
            "embarrassment",
            "shyness",
            "surprise",
            "curiosity",
            "sleepiness",
            "focus",
        }
    ),
    "dramatic_pause": frozenset(),
}

_VOCALIZATION_INTENTS: dict[VocalizationEvent, frozenset[IntentLabel]] = {
    "laughter": frozenset({"play", "celebrate"}),
    "giggle": frozenset(),
    "sigh": frozenset({"comfort", "apologize"}),
    "hesitation": frozenset({"ask", "apologize"}),
    "dramatic_pause": frozenset(),
}

_VOCALIZATION_THRESHOLD = 0.25
_PAUSE_THRESHOLD = 0.12


def _add_warning(warnings: list[str], code: str) -> None:
    if code not in warnings:
        warnings.append(code)


def _add_style(styles: list[str], tag: str) -> None:
    if tag not in styles:
        styles.append(tag)


def _is_finite_number(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        try:
            return math.isfinite(float(value))
        except OverflowError:
            return False
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def _parse_vad(value: object) -> tuple[float, float, float] | None:
    if not isinstance(value, Mapping):
        return None
    if not all(key in value for key in _VAD_KEYS):
        return None
    numbers: list[float] = []
    for key in _VAD_KEYS:
        raw = value[key]
        if not _is_finite_number(raw):
            return None
        numbers.append(float(raw))  # type: ignore[arg-type]
    valence, arousal, dominance = numbers
    if not (-1.0 <= valence <= 1.0):
        return None
    if not (0.0 <= arousal <= 1.0 and 0.0 <= dominance <= 1.0):
        return None
    return valence, arousal, dominance


def _parse_segment_hint(
    value: object,
) -> tuple[int, float | None, CanonicalEmotionLabel | None] | None:
    if not isinstance(value, Mapping):
        return None
    index = value.get("index")
    if not isinstance(index, int) or isinstance(index, bool) or index < 0:
        return None
    intensity: float | None = None
    if "intensity" in value:
        raw_intensity = value["intensity"]
        if not _is_finite_number(raw_intensity):
            return None
        intensity = float(raw_intensity)  # type: ignore[arg-type]
    label: CanonicalEmotionLabel | None = None
    if "emotion" in value:
        raw_label = value["emotion"]
        if not isinstance(raw_label, str) or raw_label not in CANONICAL_EMOTION_LABELS:
            return None
        label = cast(CanonicalEmotionLabel, raw_label)
    return index, intensity, label


def _effective_habit(habit: float, profile: CharacterSpeechProfile) -> float:
    return (
        habit
        * (0.5 + 0.5 * profile.expression.expressiveness)
        * (1.0 - 0.4 * profile.expression.emotional_restraint)
    )


def _vocalization_suitable(
    event: VocalizationEvent,
    emotion: CanonicalEmotion,
    intent: IntentLabel,
) -> bool:
    if event == "dramatic_pause":
        return True
    return (
        emotion.primary in _VOCALIZATION_EMOTIONS[event]
        or intent in _VOCALIZATION_INTENTS[event]
    )


class SpeechDirector:
    """Turn validated engine emotion and untrusted metadata into a SpeechIR."""

    def plan(
        self,
        profile: CharacterSpeechProfile | None,
        emotion: CanonicalEmotion,
        text: str,
        character_version: int,
        character_id: UUID | None = None,
        intent: IntentLabel | None = None,
        situation: SituationLabel = "normal",
        work_context: bool = False,
        proposal: Mapping[str, Any] | None = None,
        utterance_id: UUID | None = None,
        generation_id: UUID | None = None,
        recent_vocalizations: Sequence[VocalizationEvent] = (),
    ) -> SpeechPlan:
        warnings: list[str] = []

        if not isinstance(emotion, CanonicalEmotion):
            raise TypeError("emotion must be a CanonicalEmotion")
        if (
            not isinstance(character_version, int)
            or isinstance(character_version, bool)
            or character_version < 0
        ):
            raise ValueError("character_version must be a non-negative integer")

        validated_text = validate_speech_text(text)

        if not isinstance(profile, CharacterSpeechProfile):
            profile = default_profile(character_id)
            _add_warning(warnings, "profile_default_fallback")

        if situation not in SITUATION_LABELS:
            _add_warning(warnings, "situation_invalid")
            situation = "normal"

        if intent is not None and intent not in INTENT_LABELS:
            _add_warning(warnings, "intent_invalid")
            intent = None

        resolved_intent: IntentLabel = intent if intent is not None else "neutral"
        parsed_hints: list[tuple[int, float | None, CanonicalEmotionLabel | None]] = []

        if proposal is not None:
            if not isinstance(proposal, Mapping):
                _add_warning(warnings, "proposal_invalid")
            else:
                unknown_keys = [
                    key for key in proposal if key not in _KNOWN_PROPOSAL_KEYS
                ]
                if unknown_keys:
                    _add_warning(warnings, "proposal_ignored_fields")

                if "intent" in proposal:
                    raw_intent = proposal["intent"]
                    if isinstance(raw_intent, str) and raw_intent in INTENT_LABELS:
                        if intent is None:
                            resolved_intent = cast(IntentLabel, raw_intent)
                    else:
                        _add_warning(warnings, "proposal_invalid:intent")

                if "emotion_label" in proposal:
                    raw_label = proposal["emotion_label"]
                    if (
                        not isinstance(raw_label, str)
                        or raw_label not in CANONICAL_EMOTION_LABELS
                    ):
                        _add_warning(warnings, "proposal_invalid:emotion_label")
                    else:
                        proposed_label = cast(CanonicalEmotionLabel, raw_label)
                        if proposed_label not in (
                            emotion.primary,
                            emotion.secondary,
                        ):
                            _add_warning(warnings, "emotion_label_conflict")

                if "vad" in proposal:
                    parsed_vad = _parse_vad(proposal["vad"])
                    if parsed_vad is None:
                        _add_warning(warnings, "proposal_invalid:vad")
                    else:
                        proposed_valence, proposed_arousal, _ = parsed_vad
                        sign_opposite = (
                            proposed_valence > 0 and emotion.valence < 0
                        ) or (proposed_valence < 0 and emotion.valence > 0)
                        if (
                            sign_opposite
                            or abs(proposed_arousal - emotion.arousal) > 0.35
                        ):
                            _add_warning(warnings, "proposal_vad_conflict")

                if "segment_hints" in proposal:
                    raw_hints = proposal["segment_hints"]
                    if not isinstance(raw_hints, list):
                        _add_warning(warnings, "proposal_invalid:segment_hints")
                    else:
                        for item in raw_hints:
                            parsed_hint = _parse_segment_hint(item)
                            if parsed_hint is None:
                                _add_warning(warnings, "proposal_invalid:segment_hints")
                                continue
                            parsed_hints.append(parsed_hint)

        max_allowed = profile.expression_policy.max_intensity
        styles: list[str] = []
        suppress_vocalizations = False

        situation_cap: float | None = None
        if situation == "warning" or work_context:
            situation_cap = 0.5
        if situation == "sensitive":
            situation_cap = 0.4 if situation_cap is None else min(situation_cap, 0.4)
        if situation_cap is not None:
            max_allowed = min(max_allowed, situation_cap)

        expression = profile.expression
        override = profile.emotion_overrides.get(emotion.primary)
        intensity_multiplier = (
            override.intensity_multiplier if override is not None else 1.0
        )
        rate_multiplier = (
            override.speaking_rate_multiplier if override is not None else 1.0
        )

        intensity = (
            emotion.intensity
            * (0.5 + 0.5 * expression.expressiveness)
            * (1.0 - 0.5 * expression.emotional_restraint)
            * intensity_multiplier
        )
        intent_rate_factor = 0.94 if resolved_intent == "comfort" else 1.0
        rate = (
            profile.baseline.speaking_rate
            * rate_multiplier
            * intent_rate_factor
            * (
                1.0
                + 0.05 * (expression.assertiveness - 0.5)
                - 0.03 * (expression.formality - 0.5)
            )
        )

        if resolved_intent == "warn":
            suppress_vocalizations = True
            max_allowed = min(max_allowed, 0.5)

        if expression.warmth >= 0.6:
            _add_style(styles, "warm")
        if expression.expressiveness >= 0.6:
            _add_style(styles, "expressive")
        if expression.formality >= 0.65:
            _add_style(styles, "formal")
        if expression.emotional_restraint >= 0.6 or resolved_intent == "warn":
            _add_style(styles, "restrained")
        if expression.assertiveness >= 0.6:
            _add_style(styles, "firm")
        if (
            expression.playfulness >= 0.5
            and situation not in ("warning", "sensitive")
            and not work_context
            and resolved_intent != "warn"
        ):
            _add_style(styles, "playful")
        if (
            emotion.primary == "affection"
            or situation == "sensitive"
            or resolved_intent == "comfort"
        ):
            _add_style(styles, "gentle")
        if emotion.primary in ("sadness", "concern") or resolved_intent == "comfort":
            _add_style(styles, "reassuring")
        if resolved_intent == "encourage":
            _add_style(styles, "encouraging")

        intensity = min(max_allowed, max(0.0, intensity))
        rate = min(2.0, max(0.5, rate))

        segment_texts = split_speech_segments(validated_text)
        speech_count = len(segment_texts)
        hint_intensity: dict[int, float] = {}
        for index, hint_value, _hint_label in parsed_hints:
            if index >= speech_count:
                _add_warning(warnings, "proposal_invalid:segment_hints")
                continue
            if hint_value is not None:
                hint_intensity[index] = min(hint_value, intensity)

        speech_entries: list[tuple[str, SegmentEmotion]] = []
        for index, segment_text in enumerate(segment_texts):
            seg_intensity = hint_intensity.get(index, intensity)
            seg_intensity = min(max_allowed, max(0.0, seg_intensity))
            seg_secondary = emotion.secondary
            if seg_secondary == emotion.primary:
                seg_secondary = None
            speech_entries.append(
                (
                    segment_text,
                    SegmentEmotion(
                        primary=emotion.primary,
                        secondary=seg_secondary,
                        intensity=seg_intensity,
                    ),
                )
            )

        recent_events: frozenset[str] = frozenset()
        if isinstance(recent_vocalizations, Sequence) and not isinstance(
            recent_vocalizations, (str, bytes)
        ):
            recent_events = frozenset(
                item for item in recent_vocalizations[-3:] if isinstance(item, str)
            )

        allowed_events: tuple[VocalizationEvent, ...]
        if work_context:
            allowed_events = ()
        else:
            allowed_events = SITUATION_VOCALIZATION_ALLOWLIST[situation]

        vocalizations: list[tuple[VocalizationEvent, float]] = []
        pause_duration: int | None = None
        if not suppress_vocalizations:
            disabled = set(profile.disabled_vocalizations)
            for event in allowed_events:
                if event == "dramatic_pause":
                    continue
                if event in disabled or event in recent_events:
                    continue
                habit = getattr(profile.habits, _VOCALIZATION_HABIT_FIELD[event])
                effective = _effective_habit(habit, profile)
                if effective < _VOCALIZATION_THRESHOLD:
                    continue
                if not _vocalization_suitable(event, emotion, resolved_intent):
                    continue
                vocal_intensity = min(max_allowed, max(0.0, 0.15 + effective * 0.35))
                vocalizations.append((event, vocal_intensity))
                break
            if (
                "dramatic_pause" in allowed_events
                and "dramatic_pause" not in disabled
                and "dramatic_pause" not in recent_events
                and len(segment_texts) >= 2
                and _effective_habit(profile.habits.dramatic_pauses, profile)
                >= _PAUSE_THRESHOLD
            ):
                pause_duration = round(200 + profile.habits.dramatic_pauses * 400)

        entries: list[tuple[str, Any]] = []
        for index, (segment_text, seg_emotion) in enumerate(speech_entries):
            entries.append(("speech", (segment_text, seg_emotion)))
            if index == 0:
                for event, vocal_intensity in vocalizations:
                    entries.append(("vocalization", (event, vocal_intensity)))
                if pause_duration is not None:
                    entries.append(("pause", pause_duration))

        segments: list[Segment] = []
        for index, (kind, payload) in enumerate(entries, start=1):
            segment_id = f"seg_{index}"
            if kind == "speech":
                segment_text, seg_emotion = payload
                segments.append(
                    SpeechSegment(id=segment_id, text=segment_text, emotion=seg_emotion)
                )
            elif kind == "vocalization":
                event, vocal_intensity = payload
                segments.append(
                    VocalizationSegment(
                        id=segment_id,
                        event=event,
                        intensity=vocal_intensity,
                    )
                )
            else:
                segments.append(PauseSegment(id=segment_id, duration_ms=payload))

        joined_text = "".join(
            segment.text for segment in segments if isinstance(segment, SpeechSegment)
        )
        if joined_text != validated_text:
            raise ValueError("speech segments must preserve the original text")

        delivery = Delivery(
            style=tuple(styles),
            rate=rate,
            pitch_semitones=profile.baseline.pitch_offset_semitones,
            gain_db=profile.baseline.volume_gain_db,
            breathiness=profile.baseline.breathiness,
            pitch_variation=profile.baseline.pitch_variation,
            transition_smoothing=profile.expression_policy.transition_smoothing,
            preserve_voice_identity=profile.expression_policy.preserve_voice_identity,
        )

        ir = SpeechIR(
            utterance_id=utterance_id or uuid4(),
            generation_id=generation_id or uuid4(),
            character_id=profile.character_id,
            character_version=character_version,
            speech_config_id=profile.speech_config_id,
            profile_version=profile.version,
            mapping_version=MAPPING_VERSION,
            voice_profile_id=profile.voice_profile_id,
            language=profile.baseline.language,
            emotion=emotion,
            intent=resolved_intent,
            situation=situation,
            work_context=bool(work_context),
            delivery=delivery,
            segments=tuple(segments),
        )
        return SpeechPlan(ir=ir, warnings=tuple(warnings))

    def direct(
        self,
        profile: CharacterSpeechProfile | None,
        emotion: CanonicalEmotion,
        text: str,
        character_version: int,
        character_id: UUID | None = None,
        intent: IntentLabel | None = None,
        situation: SituationLabel = "normal",
        work_context: bool = False,
        proposal: Mapping[str, Any] | None = None,
        utterance_id: UUID | None = None,
        generation_id: UUID | None = None,
        recent_vocalizations: Sequence[VocalizationEvent] = (),
    ) -> SpeechIR:
        return self.plan(
            profile,
            emotion,
            text,
            character_version,
            character_id=character_id,
            intent=intent,
            situation=situation,
            work_context=work_context,
            proposal=proposal,
            utterance_id=utterance_id,
            generation_id=generation_id,
            recent_vocalizations=recent_vocalizations,
        ).ir
