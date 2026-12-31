"""TTS text filtering and speech diagnostics remain pure and log-safe."""

import asyncio
import base64
import logging
from collections.abc import Sequence
from uuid import uuid4

import pytest

from pda_api.speech_output import MAX_AUDIO_BYTES, MAX_CHUNK_BYTES, synthesize_sentence
from pda_providers.speech import (
    SpeechCapabilities,
    SpeechProviderError,
    SpeechRequest,
    TTSProvider,
)
from pda_providers.speech_text import (
    SpeechTextFilter,
    non_speech_codepoints,
    speech_text_diagnostics,
    strip_non_speech_text,
)


def _feed_all(text: str) -> tuple[str, int]:
    speech_filter = SpeechTextFilter()
    output = speech_filter.feed(text) + speech_filter.finish()
    return output, speech_filter.suppressed_bytes


def _feed_chunks(chunks: Sequence[str]) -> tuple[str, int]:
    speech_filter = SpeechTextFilter()
    parts = [speech_filter.feed(chunk) for chunk in chunks]
    parts.append(speech_filter.finish())
    return "".join(parts), speech_filter.suppressed_bytes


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


class _FixedBytesTTS:
    def __init__(self, audio: bytes) -> None:
        self.audio = audio

    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(voices=("alloy",))

    async def synthesize(self, request: SpeechRequest):
        del request
        yield self.audio


def test_speech_audio_limit_allows_exactly_sixty_seconds_per_sentence() -> None:
    assert MAX_AUDIO_BYTES == 24000 * 2 * 60
    chunks: list[bytes] = []
    failures: list[str] = []

    async def provider_getter() -> TTSProvider:
        return _FixedBytesTTS(b"\x01\x00" * (MAX_AUDIO_BYTES // 2))

    async def emit_chunk(audio: str, sample_rate: int) -> None:
        assert sample_rate == 24000
        decoded = base64.b64decode(audio)
        assert len(decoded) <= MAX_CHUNK_BYTES
        chunks.append(decoded)

    async def emit_failure(code: str) -> None:
        failures.append(code)

    result = asyncio.run(
        synthesize_sentence(
            "정확히 육십 초.",
            provider_getter=provider_getter,
            voice="alloy",
            language=None,
            style=None,
            emit_chunk=emit_chunk,
            emit_failure=emit_failure,
        )
    )
    assert result == "ok"
    assert failures == []
    assert len(chunks) == 352
    assert sum(len(chunk) for chunk in chunks) == MAX_AUDIO_BYTES


def test_speech_audio_limit_marks_sentence_limited_with_failure_diagnostics(
    caplog: pytest.LogCaptureFixture,
) -> None:
    turn_id = uuid4()
    chunks: list[str] = []
    failures: list[str] = []

    async def provider_getter() -> TTSProvider:
        return _FixedBytesTTS(b"\x01\x00" * (MAX_AUDIO_BYTES // 2 + 1))

    async def emit_chunk(audio: str, sample_rate: int) -> None:
        del sample_rate
        chunks.append(audio)

    async def emit_failure(code: str) -> None:
        failures.append(code)

    with caplog.at_level(logging.DEBUG, logger="pda_api.speech_output"):
        result = asyncio.run(
            synthesize_sentence(
                "잘 자요. 🌙",
                provider_getter=provider_getter,
                voice="alloy",
                language=None,
                style=None,
                emit_chunk=emit_chunk,
                emit_failure=emit_failure,
                turn_id=turn_id,
                sentence_index=4,
            )
        )
    assert result == "limited"
    assert failures == ["audio_limit"]
    assert chunks == []
    logged = caplog.text
    assert f"turn_id={turn_id}" in logged
    assert "sentence_index=4" in logged
    assert "code=audio_limit" in logged
    assert "error=SpeechProviderError" in logged
    assert "speech_text_filtered" in logged
    assert "non_speech=[]" in logged
    assert "text_len=" in logged
    assert "잘 자요" not in logged
    assert "🌙" not in logged


class _FailingTTS:
    async def capabilities(self) -> SpeechCapabilities:
        return SpeechCapabilities(voices=("alloy",))

    async def synthesize(self, request: SpeechRequest):
        del request
        yield b"\x01\x00"
        raise SpeechProviderError("invalid_request")


def test_speech_filter_removes_backtick_fences_with_info_and_trailing_close() -> None:
    text = "앞 문장.\n   ```python title\nprint('hi')\n``` \t\n뒤 문장."
    assert _feed_all(text) == (
        "앞 문장.\n뒤 문장.",
        len("   ```python title\nprint('hi')\n``` \t\n"),
    )


def test_speech_filter_removes_tilde_fences_and_allows_trailing_close() -> None:
    text = "A\n  ~~~~ info\ncode\n~~~  \nB"
    assert _feed_all(text) == ("A\nB", len("  ~~~~ info\ncode\n~~~  \n"))


def test_speech_filter_ignores_fence_indented_by_four_spaces() -> None:
    text = "A\n    ```\ncode"
    assert _feed_all(text) == (text, 0)


def test_speech_filter_requires_closing_fence_to_have_only_trailing_space() -> None:
    text = "A\n```\ncode\n```x\nstill code\n```\nB"
    assert _feed_all(text) == ("A\nB", len("```\ncode\n```x\nstill code\n```\n"))


def test_speech_filter_suppresses_unclosed_fence_through_finish() -> None:
    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("A\n```python\ncode") == "A\n"
    assert speech_filter.finish() == ""
    assert speech_filter.suppressed_bytes == len("```python\ncode")


def test_speech_filter_keeps_inline_code_backticks_as_text() -> None:
    text = "코드 `foo`와 ``bar``는 그대로예요."
    assert _feed_all(text) == (text, 0)
    at_line_start = "`foo`도 그대로예요."
    assert _feed_all(at_line_start) == (at_line_start, 0)


def test_speech_filter_removes_single_line_and_multiline_display_math() -> None:
    assert _feed_all("값은 $$x^2$$ 입니다.") == ("값은  입니다.", len("$$x^2$$"))
    text = "앞.\n$$\na = b\nc = d\n$$\n뒤."
    assert _feed_all(text) == ("앞.\n\n뒤.", len("$$\na = b\nc = d\n$$"))


def test_speech_filter_removes_display_math_across_sentence_boundary() -> None:
    text = "문장 하나. $$a\nb$$ 문장 둘."
    assert _feed_all(text) == ("문장 하나.  문장 둘.", len("$$a\nb$$"))


def test_speech_filter_suppresses_unclosed_display_math_through_finish() -> None:
    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("앞. $$x = y\nmore") == "앞. "
    assert speech_filter.finish() == ""
    assert speech_filter.suppressed_bytes == len("$$x = y\nmore")


def test_speech_filter_removes_inline_math_and_escapes() -> None:
    assert _feed_all("수식 $x^2 + 1$은 중요해요.") == (
        "수식 은 중요해요.",
        len("$x^2 + 1$"),
    )
    assert _feed_all("$a$와 $b$예요.") == ("와 예요.", len("$a$$b$"))
    assert _feed_all("$a\\$b$") == ("", len("$a\\$b$"))
    assert _feed_all("가격은 \\$5예요.") == ("가격은 $5예요.", 1)


def test_speech_filter_passes_invalid_inline_math_as_literal_text() -> None:
    cases = (
        "가격은 $5 and $10이에요.",
        "$ x$",
        "$x $ y",
        "$x\ny$",
        "$x + y",
        "가격은 $5",
    )
    for text in cases:
        assert _feed_all(text) == (text, 0), text


def test_speech_filter_handles_display_math_before_inline_math() -> None:
    assert _feed_all("$$x$$와 $y$") == ("와 ", len("$$x$$$y$"))
    assert _feed_all("$$$$") == ("", len("$$$$"))


def test_speech_filter_reports_suppressed_utf8_bytes() -> None:
    speech_filter = SpeechTextFilter()
    output = speech_filter.feed("앞\n```\n한글\n```\n뒤") + speech_filter.finish()
    assert output == "앞\n뒤"
    suppressed = "```\n한글\n```\n".encode()
    assert speech_filter.suppressed_bytes == len(suppressed)


def test_speech_filter_preserves_mixed_korean_and_inline_code() -> None:
    text = "오늘은 `코드`와 $x$를 빼고, $$y$$도 빼요.\n```\nblock\n```\n끝. 🌙"
    expected = "오늘은 `코드`와 를 빼고, 도 빼요.\n끝. 🌙"
    assert _feed_all(text) == (expected, len("$x$$$y$$```\nblock\n```\n"))


def test_speech_filter_holds_ambiguous_trailing_characters_until_resolved() -> None:
    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("가격 \\") == "가격 "
    assert speech_filter.feed("$5") == "$5"

    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("값 $") == "값 "
    assert speech_filter.feed("x$") == ""
    assert speech_filter.finish() == ""

    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("문장\n``") == "문장\n"
    assert speech_filter.feed("x") == "``x"

    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("문장\n``") == "문장\n"
    assert speech_filter.feed("`py\ncode\n```\n끝") == "끝"

    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("수식 $x") == "수식 "
    assert speech_filter.feed("+1$ 끝") == " 끝"

    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("수식 $x") == "수식 "
    assert speech_filter.feed("\n다음") == "$x\n다음"


def test_speech_filter_finish_flushes_literal_holdbacks_and_suppresses_structures() -> (
    None
):
    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("값 $") == "값 "
    assert speech_filter.finish() == "$"

    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("끝 \\") == "끝 "
    assert speech_filter.finish() == "\\"

    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("\n``") == "\n"
    assert speech_filter.finish() == "``"

    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("앞 $x") == "앞 "
    assert speech_filter.finish() == "$x"

    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("앞\n```py\nx") == "앞\n"
    assert speech_filter.finish() == ""
    assert speech_filter.suppressed_bytes == len("```py\nx")

    speech_filter = SpeechTextFilter()
    assert speech_filter.feed("앞 $$x") == "앞 "
    assert speech_filter.finish() == ""
    assert speech_filter.suppressed_bytes == len("$$x")

    assert speech_filter.finish() == ""
    with pytest.raises(RuntimeError):
        speech_filter.feed("late")


def test_speech_filter_output_is_invariant_under_arbitrary_delta_splits() -> None:
    texts = (
        "리만 제타. $$\\zeta(s) = \\sum_{n=1}^{\\infty} \\frac{1}{n^s}$$ 설명.",
        "```python\nprint('x')\n```\n뒤 $x^2$ 문장. 가격 \\$5와 $5.",
        "  ~~~\ncode $not$\n~~~ \n값은 $a\\$b$와 $x\n y$입니다. `foo` 끝.",
        "앞 `` 뒤",
        "앞 $x",
        "앞 \\",
        "문장 끝\n``",
        "중간 $$x\n미종결",
        "중간\n```\n미종결",
        "가격 $5 and $10",
    )
    for text in texts:
        baseline = _feed_all(text)
        for size in (1, 2, 3):
            chunks = [text[index : index + size] for index in range(0, len(text), size)]
            assert _feed_chunks(chunks) == baseline, (text, size)
        pattern = (1, 3, 2, 1, 4, 3)
        chunks = []
        position = 0
        pattern_index = 0
        while position < len(text):
            width = pattern[pattern_index % len(pattern)]
            chunks.append(text[position : position + width])
            position += width
            pattern_index += 1
        assert _feed_chunks(chunks) == baseline, text

    assert _feed_chunks(["앞 ", "", "$$x", "", "$$", " 뒤"]) == _feed_all("앞 $$x$$ 뒤")


def test_speech_failure_log_correlates_turn_and_diagnostics_without_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    turn_id = uuid4()
    failures: list[str] = []

    async def provider_getter() -> TTSProvider:
        return _FailingTTS()

    async def emit_chunk(audio: str, sample_rate: int) -> None:
        del audio, sample_rate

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
