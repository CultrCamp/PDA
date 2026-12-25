"""Deterministic Memory and personality-experience roles (no extra LLM calls)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import UUID

from pda_memory.model import (
    MemoryProposal,
    MemorySource,
    PersonalityProposal,
    RelationshipDelta,
)

_SENTENCE_SPLIT = re.compile(r"(?<=[.!?。！？])\s+|\n+")
_PREFERENCE_PATTERNS = (
    re.compile(
        r"(?:저는|나는|내가)\s+(?P<item>.+?)(?:을|를)\s*(?:좋아해|좋아해요|좋아한다|선호해|선호해요|즐겨|자주\s*해)"
    ),
    re.compile(
        r"\bI\s+(?:really\s+)?(?:like|love|prefer|enjoy)\s+(?P<item>.+)", re.IGNORECASE
    ),
)
_IDENTITY_PATTERNS = (
    re.compile(r"제\s*이름은\s*(?P<item>.+?)(?:이에요|예요|입니다|라고\s*해요)"),
    re.compile(r"\bMy\s+name\s+is\s+(?P<item>.+)", re.IGNORECASE),
)
_ROUTINE_MARKERS = ("매일", "항상", "자주", "보통", "every day", "always", "usually")
_EPISODIC_MARKERS = ("어제", "오늘", "지난주", "yesterday", "today", "last week")
_SELF_MARKERS = (
    "너를",
    "당신을",
    "너가",
    "네가 좋아",
    "you are",
    "I like you",
    "I love you",
)
_INFERRED_MARKERS = ("아마", "아마도", "probably", "maybe", "seems like", "것 같아")

_WARMTH_SIGNALS = (
    "고마워",
    "고마워요",
    "감사",
    "좋아",
    "좋았어",
    "행복",
    "사랑",
    "반가워",
    "thank",
    "love",
    "appreciate",
    "happy",
    "great",
    "wonderful",
)
_PLAYFUL_SIGNALS = (
    "재밌",
    "재미있",
    "웃겨",
    "웃긴",
    "농담",
    "ㅋㅋ",
    "haha",
    "funny",
    "fun",
    "playful",
)
_CASUAL_SIGNALS = ("편하게", "반말", "casual", "informal")
_FORMAL_SIGNALS = ("정중", "formal", "polite", "존댓말")
_TASTE_PATTERNS = (
    re.compile(
        r"(?:저는|나는|내가)\s+(?P<item>.+?)(?:을|를)\s*(?:좋아해|좋아해요|좋아한다|선호해|즐겨)"
    ),
    re.compile(
        r"\bI\s+(?:really\s+)?(?:like|love|enjoy|prefer)\s+(?P<item>.+)", re.IGNORECASE
    ),
)
_HABIT_PATTERNS = (
    re.compile(
        r"(?:저는|나는|내가)\s*(?P<item>.+?)(?:을|를)?\s*(?:매일|항상|자주|보통)\s*(?:해|해요|한다|합니다)"
    ),
    re.compile(r"\bI\s+(?P<item>.+?)\s+(?:every day|always|usually)\b", re.IGNORECASE),
)


@dataclass(frozen=True, slots=True)
class MemoryTurnContext:
    character_id: UUID | None
    conversation_id: UUID
    turn_id: UUID
    user_text: str
    assistant_text: str = ""
    source_time: datetime | None = None
    source_kind: Literal["conversation"] = "conversation"


def _sentences(text: str) -> list[str]:
    return [part.strip() for part in _SENTENCE_SPLIT.split(text) if part.strip()]


def _source(context: MemoryTurnContext) -> MemorySource:
    return MemorySource(
        source_kind=context.source_kind,
        source_character_id=context.character_id,
        conversation_id=context.conversation_id,
        turn_id=context.turn_id,
        source_time=context.source_time,
        citation_label="conversation turn",
    )


class MemoryRole:
    """Extracts typed, evidence-backed proposals from one completed turn."""

    def propose(self, context: MemoryTurnContext) -> list[MemoryProposal]:
        proposals: list[MemoryProposal] = []
        source = _source(context)
        for sentence in _sentences(context.user_text):
            lowered = sentence.casefold()
            inferred = any(marker in lowered for marker in _INFERRED_MARKERS)
            confidence = 0.45 if inferred else 0.85
            fact_kind = "inferred" if inferred else "explicit"
            kind = "semantic"
            area = "personal"
            scope_kind = "owner_shared"
            character_id = None
            layer = "long_term"
            importance = 0.55

            if (
                any(marker in lowered for marker in _SELF_MARKERS)
                and context.character_id
            ):
                kind = "relational"
                area = "self"
                scope_kind = "character"
                character_id = context.character_id
                confidence = max(confidence, 0.8)
                importance = 0.65
            elif (
                any(marker in lowered for marker in _EPISODIC_MARKERS)
                and context.character_id
            ):
                kind = "episodic"
                scope_kind = "character"
                character_id = context.character_id
            elif any(pattern.search(sentence) for pattern in _IDENTITY_PATTERNS):
                kind = "semantic"
                area = "personal"
                importance = 0.75
            elif any(marker in lowered for marker in _ROUTINE_MARKERS) or any(
                pattern.search(sentence) for pattern in _HABIT_PATTERNS
            ):
                kind = "procedural"
                area = "personal"
            elif any(pattern.search(sentence) for pattern in _PREFERENCE_PATTERNS):
                kind = "semantic"
                area = "personal"
                importance = 0.65

            if not self._is_worth_storing(sentence):
                continue
            proposals.append(
                MemoryProposal(
                    op="create",
                    type=kind,
                    area=area,
                    layer=layer,
                    scope_kind=scope_kind,
                    character_id=character_id,
                    origin_character_id=context.character_id,
                    content=sentence[:4000],
                    sources=(source,),
                    fact_kind=fact_kind,
                    confidence=confidence,
                    importance=importance,
                    reason="extracted from conversation turn",
                )
            )
        return proposals

    def _is_worth_storing(self, sentence: str) -> bool:
        if any(pattern.search(sentence) for pattern in _PREFERENCE_PATTERNS):
            return True
        if any(pattern.search(sentence) for pattern in _IDENTITY_PATTERNS):
            return True
        if any(pattern.search(sentence) for pattern in _HABIT_PATTERNS):
            return True
        lowered = sentence.casefold()
        if any(marker in lowered for marker in _ROUTINE_MARKERS):
            return True
        if any(marker in lowered for marker in _EPISODIC_MARKERS):
            return True
        if any(marker in lowered for marker in _SELF_MARKERS):
            return True
        return bool(any(marker in lowered for marker in _INFERRED_MARKERS))


class PersonalityExperienceRole:
    """Derives a bounded mutable-trait proposal from a supportive turn."""

    def propose(self, user_text: str, assistant_text: str = "") -> PersonalityProposal:
        lowered = user_text.casefold()
        warmth = 0.05 if any(signal in lowered for signal in _WARMTH_SIGNALS) else 0.0
        playfulness = (
            0.04 if any(signal in lowered for signal in _PLAYFUL_SIGNALS) else 0.0
        )
        formality = 0.0
        if any(signal in lowered for signal in _CASUAL_SIGNALS):
            formality = -0.04
        elif any(signal in lowered for signal in _FORMAL_SIGNALS):
            formality = 0.04

        tone_add: tuple[str, ...] = ()
        if warmth > 0:
            tone_add = ("warm",)
        elif playfulness > 0:
            tone_add = ("playful",)
        elif formality > 0:
            tone_add = ("polite",)
        elif formality < 0:
            tone_add = ("casual",)

        taste = self._extract(_TASTE_PATTERNS, user_text)
        habit = self._extract(_HABIT_PATTERNS, user_text)
        reason_parts = [
            part
            for part, active in (
                ("warmth", warmth != 0),
                ("playfulness", playfulness != 0),
                ("formality", formality != 0),
                ("taste", taste is not None),
                ("habit", habit is not None),
            )
            if active
        ]
        return PersonalityProposal(
            tone_tags_add=tone_add,
            tastes_add=(taste,) if taste else (),
            habits_add=(habit,) if habit else (),
            relationship_delta=RelationshipDelta(
                warmth=warmth, playfulness=playfulness, formality=formality
            ),
            reason="conversation experience: " + ", ".join(reason_parts)
            if reason_parts
            else "conversation experience",
        )

    def _extract(self, patterns: tuple[re.Pattern[str], ...], text: str) -> str | None:
        for pattern in patterns:
            match = pattern.search(text)
            if match:
                item = " ".join(match.group("item").split())[:80]
                if item:
                    return item
        return None
