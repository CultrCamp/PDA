"""Pure text helpers for TTS input and log-safe speech diagnostics.

Some speech engines reject emoji/pictograph input with HTTP 400. The filter
here is applied only to text sent to TTS providers; stored chat events and
rendered messages keep their original text. Diagnostics report lengths and
non-speech code points instead of conversation text (AGENTS.md 3.5).
"""

from __future__ import annotations

import unicodedata
from typing import Literal

_MAX_REPORTED_NON_SPEECH = 16

type _FilterState = Literal["none", "fence", "display"]
type _FenceLineMode = Literal["leading", "run", "trailing", "invalid"]


def _is_non_speech_char(char: str) -> bool:
    code = ord(char)
    # Keep every ASCII character: letters, digits, whitespace, punctuation.
    if code < 0x80:
        return False
    # Emoji sequence controls:
    # U+200D zero-width joiner, U+20E3 combining enclosing keycap,
    # U+FE00-U+FE0F variation selectors (U+FE0F emoji presentation),
    # U+E0020-U+E007F tag characters used by subdivision flags.
    if code in {0x200D, 0x20E3} or 0xFE00 <= code <= 0xFE0F:
        return True
    if 0xE0020 <= code <= 0xE007F:
        return True
    # Emoji/pictograph blocks:
    # U+1F000-U+1FAFF: mahjong/domino/playing cards, enclosed alphanumerics
    #   and regional indicators (flags), misc symbols & pictographs, emoticons,
    #   transport & map, supplemental symbols, extended-A pictographs, and
    #   skin-tone modifier components U+1F3FB-U+1F3FF.
    # U+2300-U+23FF: miscellaneous technical emoji (watch, hourglass, ...).
    # U+2600-U+27BF: miscellaneous symbols and dingbats.
    # U+2B00-U+2BFF: miscellaneous symbols and arrows used as emoji.
    if (
        0x1F000 <= code <= 0x1FAFF
        or 0x2300 <= code <= 0x23FF
        or 0x2600 <= code <= 0x27BF
        or 0x2B00 <= code <= 0x2BFF
    ):
        return True
    # Symbol/decorative categories outside those blocks (e.g. ©, ™, °, ♪).
    # Hangul/CJK are Lo and punctuation is P*; neither is So/Sk. ASCII Sk
    # punctuation such as ^ and ` is already preserved above.
    return unicodedata.category(char) in {"So", "Sk"}


def strip_non_speech_text(text: str) -> str:
    """Remove emoji/pictograph and emoji-control characters from TTS input.

    Returns an empty string when only non-speech characters or whitespace
    remain; callers must skip that sentence's synthesis. Whitespace in
    non-empty text is preserved so existing speech pacing is unchanged.
    """
    filtered = "".join(char for char in text if not _is_non_speech_char(char))
    if not filtered.strip():
        return ""
    return filtered


def non_speech_codepoints(
    text: str, *, limit: int = _MAX_REPORTED_NON_SPEECH
) -> list[str]:
    """Return unique non-speech code points in order, bounded for log size."""
    result: list[str] = []
    seen: set[str] = set()
    for char in text:
        if not _is_non_speech_char(char):
            continue
        token = f"U+{ord(char):04X}"
        if token in seen:
            continue
        seen.add(token)
        result.append(token)
        if len(result) >= limit:
            break
    return result


def speech_text_diagnostics(text: str) -> str:
    """Log-safe summary: character length plus non-speech code points."""
    tokens = ",".join(non_speech_codepoints(text))
    return f"text_len={len(text)} non_speech=[{tokens}]"


class SpeechTextFilter:
    """Streaming filter that drops code fences and math from TTS input.

    The filter accepts text delta by delta via ``feed`` and emits only the
    speakable text that is already decided. Multi-line constructs (fenced
    code blocks and display math) and inline math follow the same rules as
    ``apps/web/src/mathText.ts`` for inline segments. Only the TTS input is
    filtered; callers keep the original event and message text untouched.

    A short suffix can be held back until the next delta disambiguates it
    (a trailing backslash, a line-start fence candidate shorter than three
    characters, a trailing dollar sign, or an unclosed inline-math
    candidate). ``finish`` resolves that suffix at the end of a turn.
    """

    def __init__(self) -> None:
        self._state: _FilterState = "none"
        self._buffer = ""
        self._line_start = True
        self._finished = False
        self._suppressed_bytes = 0
        self._fence_char = ""
        self._fence_opening_line = False
        self._fence_line_mode: _FenceLineMode = "leading"
        self._fence_line_spaces = 0
        self._fence_line_run = 0
        self._display_pending_dollar = False

    @property
    def suppressed_bytes(self) -> int:
        """UTF-8 bytes consumed by the filter without being emitted."""
        return self._suppressed_bytes

    def feed(self, text: str) -> str:
        """Consume the next streamed delta and return newly speakable text."""
        if self._finished:
            raise RuntimeError("SpeechTextFilter.feed called after finish")
        if not text:
            return ""
        self._buffer += text
        return self._advance(final=False)

    def finish(self) -> str:
        """Flush or suppress held-back text at the end of the turn."""
        if self._finished:
            return ""
        self._finished = True
        return self._advance(final=True)

    def _advance(self, *, final: bool) -> str:
        emitted: list[str] = []
        while self._buffer:
            if self._state == "fence":
                if not self._consume_fence(final=final):
                    break
                continue
            if self._state == "display":
                if not self._consume_display():
                    break
                continue
            if not self._consume_none(emitted, final=final):
                break
        return "".join(emitted)

    def _consume_none(self, emitted: list[str], *, final: bool) -> bool:
        buf = self._buffer
        if self._line_start:
            spaces = 0
            while spaces < len(buf) and spaces <= 3 and buf[spaces] == " ":
                spaces += 1
            if spaces >= 4:
                emitted.append(buf[:spaces])
                self._consume_prefix(spaces)
                self._line_start = False
                return True
            if spaces == len(buf):
                if not final:
                    return False
                emitted.append(buf)
                self._consume_prefix(len(buf))
                self._line_start = False
                return True
            char = buf[spaces]
            if char in {"`", "~"}:
                run_end = spaces
                while run_end < len(buf) and buf[run_end] == char:
                    run_end += 1
                run_length = run_end - spaces
                if run_length < 3:
                    if run_end == len(buf) and not final:
                        return False
                    emitted.append(buf[:run_end])
                    self._consume_prefix(run_end)
                    self._line_start = False
                    return True
                self._suppress(buf[:run_end])
                self._consume_prefix(run_end)
                self._state = "fence"
                self._fence_char = char
                self._fence_opening_line = True
                self._reset_fence_line()
                return True
            if spaces:
                emitted.append(buf[:spaces])
                self._consume_prefix(spaces)
                self._line_start = False
                return True
            self._line_start = False

        buf = self._buffer
        char = buf[0]
        if char == "\\":
            if len(buf) == 1:
                if not final:
                    return False
                emitted.append("\\")
                self._consume_prefix(1)
                self._line_start = False
                return True
            if buf[1] == "$":
                emitted.append("$")
                self._suppressed_bytes += 1
                self._consume_prefix(2)
                self._line_start = False
                return True
            emitted.append("\\")
            self._consume_prefix(1)
            self._line_start = False
            return True
        if char == "$":
            if len(buf) == 1:
                if not final:
                    return False
                emitted.append("$")
                self._consume_prefix(1)
                self._line_start = False
                return True
            if buf[1] == "$":
                self._suppress("$$")
                self._consume_prefix(2)
                self._state = "display"
                self._display_pending_dollar = False
                self._line_start = False
                return True
            if buf[1].isspace():
                emitted.append("$")
                self._consume_prefix(1)
                self._line_start = False
                return True
            status, close = self._scan_inline(buf, final=final)
            if status == "hold":
                return False
            if status == "close":
                assert close is not None
                self._suppress(buf[: close + 1])
                self._consume_prefix(close + 1)
                self._line_start = False
                return True
            emitted.append("$")
            self._consume_prefix(1)
            self._line_start = False
            return True

        emitted.append(char)
        self._consume_prefix(1)
        self._line_start = char == "\n"
        return True

    @staticmethod
    def _scan_inline(
        buf: str, *, final: bool
    ) -> tuple[Literal["close", "literal", "hold"], int | None]:
        index = 1
        length = len(buf)
        while index < length:
            char = buf[index]
            if char in {"\n", "\r"}:
                return "literal", None
            if char == "\\":
                if index + 1 >= length:
                    return ("literal", None) if final else ("hold", None)
                following = buf[index + 1]
                if following in {"\n", "\r"}:
                    index += 1
                    continue
                index += 2
                continue
            if char == "$":
                if index > 1 and not buf[index - 1].isspace():
                    return "close", index
                return "literal", None
            index += 1
        return ("literal", None) if final else ("hold", None)

    def _consume_display(self) -> bool:
        buf = self._buffer
        index = 0
        length = len(buf)
        while index < length:
            char = buf[index]
            if self._display_pending_dollar:
                if char == "$":
                    self._suppress("$")
                    self._consume_prefix(index + 1)
                    self._state = "none"
                    self._display_pending_dollar = False
                    self._line_start = False
                    return bool(self._buffer)
                self._display_pending_dollar = False
            if char == "$":
                self._display_pending_dollar = True
            self._suppress(char)
            index += 1
        self._consume_prefix(length)
        return False

    def _consume_fence(self, *, final: bool) -> bool:
        buf = self._buffer
        index = 0
        length = len(buf)
        while index < length:
            char = buf[index]
            if self._fence_opening_line:
                self._suppress(char)
                index += 1
                if char == "\n":
                    self._fence_opening_line = False
                    self._reset_fence_line()
                continue
            if char == "\n":
                self._suppress(char)
                index += 1
                closing = self._fence_line_closes()
                self._reset_fence_line()
                if closing:
                    self._consume_prefix(index)
                    self._state = "none"
                    self._line_start = True
                    return bool(self._buffer)
                continue
            self._suppress(char)
            index += 1
            self._step_fence_line(char)
        self._consume_prefix(length)
        if final and self._fence_line_closes():
            self._state = "none"
        return False

    def _reset_fence_line(self) -> None:
        self._fence_line_mode = "leading"
        self._fence_line_spaces = 0
        self._fence_line_run = 0

    def _step_fence_line(self, char: str) -> None:
        if self._fence_line_mode == "leading":
            if char == " " and self._fence_line_spaces < 3:
                self._fence_line_spaces += 1
            elif char == self._fence_char:
                self._fence_line_mode = "run"
                self._fence_line_run = 1
            else:
                self._fence_line_mode = "invalid"
        elif self._fence_line_mode == "run":
            if char == self._fence_char:
                self._fence_line_run += 1
            elif char in {" ", "\t", "\r"}:
                self._fence_line_mode = (
                    "trailing" if self._fence_line_run >= 3 else "invalid"
                )
            else:
                self._fence_line_mode = "invalid"
        elif self._fence_line_mode == "trailing" and char not in {" ", "\t", "\r"}:
            self._fence_line_mode = "invalid"

    def _fence_line_closes(self) -> bool:
        return self._fence_line_mode == "trailing" or (
            self._fence_line_mode == "run" and self._fence_line_run >= 3
        )

    def _consume_prefix(self, length: int) -> None:
        self._buffer = self._buffer[length:]

    def _suppress(self, text: str) -> None:
        for char in text:
            self._suppressed_bytes += len(char.encode("utf-8"))
