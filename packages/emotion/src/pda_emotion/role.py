from __future__ import annotations

from dataclasses import dataclass

from pda_emotion.model import EmotionDelta, EmotionProposal, ExpressionHint

# The role only proposes small, bounded changes and hints. The engine still clamps
# every proposal, so a malformed proposal can never move state beyond its limits.
_PROPOSAL_CAPS: dict[str, float] = {
    "valence": 0.20,
    "arousal": 0.12,
    "dominance": 0.08,
    "energy": 0.10,
    "affection": 0.03,
    "familiarity": 0.03,
}

_POSITIVE = (
    "고마워",
    "고맙",
    "감사",
    "좋아",
    "행복",
    "기뻐",
    "잘했",
    "성공",
    "축하",
    "사랑",
    "반가",
    "thank",
    "happy",
    "great",
    "love",
    "nice",
    "good",
)
_NEGATIVE = (
    "슬퍼",
    "우울",
    "힘들",
    "화나",
    "짜증",
    "걱정",
    "불안",
    "무서",
    "아파",
    "실패",
    "싫어",
    "sad",
    "angry",
    "worry",
    "anxious",
    "bad",
    "tired",
)
_APOLOGY = ("미안", "죄송", "sorry", "잘못")
_PLAYFUL = ("ㅋㅋ", "하하", "농담", "장난", "funny", "haha", "joke")
_WORK = (
    "업무",
    "일정",
    "코드",
    "버그",
    "배포",
    "보고서",
    "작업",
    "마감",
    "정리",
    "deadline",
    "report",
    "code",
    "deploy",
    "task",
)


@dataclass(frozen=True, slots=True)
class TurnEmotionContext:
    user_text: str
    assistant_text: str = ""
    work_context: bool = False
    temporary: bool = False


def _contains_any(text: str, terms: tuple[str, ...]) -> bool:
    lowered = text.lower()
    return any(term in lowered for term in terms)


def _bounded(value: float, field: str) -> float:
    cap = _PROPOSAL_CAPS[field]
    return max(-cap, min(cap, value))


class EmotionRole:
    """Deterministic Emotion specialist: proposals only, never applies state."""

    def propose(self, context: TurnEmotionContext) -> EmotionProposal:
        text = f"{context.user_text}\n{context.assistant_text}".strip()
        if not text:
            return EmotionProposal(reason="no_event")

        positive = _contains_any(text, _POSITIVE)
        negative = _contains_any(text, _NEGATIVE)
        apology = _contains_any(text, _APOLOGY)
        playful = _contains_any(text, _PLAYFUL)
        work = context.work_context or _contains_any(text, _WORK)

        raw: dict[str, float] = {
            "valence": 0.0,
            "arousal": 0.0,
            "dominance": 0.0,
            "energy": 0.0,
            "affection": 0.0,
            "familiarity": 0.0,
        }
        hint: dict[str, str] = {}
        reasons: list[str] = []

        if positive:
            raw["valence"] += 0.18
            raw["arousal"] += 0.05
            raw["affection"] += 0.02
            raw["familiarity"] += 0.02
            hint["expression"] = "happy"
            hint["voice_style"] = "happy"
            reasons.append("positive")
        if negative:
            raw["valence"] -= 0.16
            raw["arousal"] += 0.08
            raw["energy"] -= 0.05
            hint.setdefault("expression", "focused")
            hint.setdefault("voice_style", "sad")
            reasons.append("negative")
        if apology:
            raw["valence"] -= 0.05
            raw["familiarity"] += 0.01
            hint["expression"] = "shy"
            hint["voice_style"] = "toneup"
            reasons.append("apology")
        if playful:
            raw["valence"] += 0.08
            raw["arousal"] += 0.08
            hint["expression"] = "amused"
            hint["voice_style"] = "happy"
            reasons.append("playful")
        if work:
            # Work accuracy and clarity take priority over emotional expression.
            for name in raw:
                raw[name] *= 0.5
            hint["expression"] = "focused"
            hint["voice_style"] = "normal"
            hint["idle"] = "attentive"
            reasons.append("work")

        delta = EmotionDelta(
            **{name: _bounded(value, name) for name, value in raw.items()}
        )
        expression = (
            ExpressionHint(**hint)
            if hint
            else None
        )
        reason = ",".join(reasons) if reasons else "neutral"
        return EmotionProposal(delta=delta, expression=expression, reason=reason)
