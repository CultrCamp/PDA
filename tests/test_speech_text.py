"""TTS text filtering and speech diagnostics remain pure and log-safe."""

import asyncio
import logging
from uuid import uuid4

import pytest

from pda_api.speech_output import synthesize_sentence
from pda_providers.speech import (
    SpeechCapabilities,
    SpeechProviderError,
    SpeechRequest,
    TTSProvider,
)
from pda_providers.speech_text import (
    non_speech_codepoints,
    speech_text_diagnostics,
    strip_non_speech_text,
)


def test_strip_non_speech_removes_emoji_from_mixed_korean_sentence() -> None:
    assert (
        strip_non_speech_text("잘 자요. 좋은 꿈 꾸세요. 🌙")
        == "잘 자요. 좋은 꿈 꾸세요. "
    )


def test_strip_non_speech_returns_empty_for_emoji_only_or_blank_input() -> None:
    assert strip_non_speech_text("") == ""
    assert strip_non_speech_text("   \t\n") == ""
    assert strip_non_speech_text("🌙") == ""
    assert strip_non_speech_text("🌙✨🎉") == ""
    assert strip_non_speech_text(" \t🌙\n") == ""


def test_strip_non_speech_removes_flags_zwj_skin_tones_and_variation_selectors() -> (
    None
):
    assert strip_non_speech_text("🇰🇷한국") == "한국"
    assert strip_non_speech_text("가족👨‍👩‍👧‍👦") == "가족"
    assert strip_non_speech_text("👍🏽최고") == "최고"
    assert strip_non_speech_text("❤️사랑") == "사랑"
    assert strip_non_speech_text("🇰🇷") == ""
    assert strip_non_speech_text("👨‍👩‍👧‍👦") == ""


def test_strip_non_speech_preserves_letters_digits_punctuation_and_cjk() -> None:
    text = "안녕, Hello 123! (좋아요?) — 中文。 「따옴표」 50% #1 a ~ ^ ` b 3.14"
    assert strip_non_speech_text(text) == text


def test_non_speech_diagnostics_report_unique_codepoints_and_length() -> None:
    assert non_speech_codepoints("🌙❤️🌙") == ["U+1F319", "U+2764", "U+FE0F"]
    assert non_speech_codepoints("평범한 문장") == []
    assert speech_text_diagnostics("비밀 🌙") == "text_len=4 non_speech=[U+1F319]"
    assert speech_text_diagnostics("평범한 문장") == "text_len=6 non_speech=[]"


class _FailingTTS:
    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(voices=("alloy",))

    async def synthesize(self, request: SpeechRequest):
        del request
        yield b"\x01\x00"
        raise SpeechProviderError("invalid_request")


def test_speech_failure_log_correlates_turn_and_diagnostics_without_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    turn_id = uuid4()
    failures: list[str] = []

    async def provider_getter() -> TTSProvider:
        return _FailingTTS()

    async def emit_chunk(audio: str) -> None:
        del audio

    async def emit_failure(code: str) -> None:
        failures.append(code)

    text = "잘 자요. 좋은 꿈 꾸세요. 🌙"
    spoken = "잘 자요. 좋은 꿈 꾸세요. "
    with caplog.at_level(logging.DEBUG, logger="pda_api.speech_output"):
        result = asyncio.run(
            synthesize_sentence(
                text,
                provider_getter=provider_getter,
                voice="alloy",
                language=None,
                style=None,
                emit_chunk=emit_chunk,
                emit_failure=emit_failure,
                turn_id=turn_id,
                sentence_index=2,
            )
        )
    assert result == "failed"
    assert failures == ["invalid_request"]
    logged = caplog.text
    assert f"turn_id={turn_id}" in logged
    assert "sentence_index=2" in logged
    assert "speech_text_filtered" in logged
    assert "removed=1" in logged
    assert f"text_len={len(spoken)}" in logged
    assert "non_speech=[]" in logged
    assert text not in logged
    assert "잘 자요" not in logged
    assert "좋은 꿈" not in logged
