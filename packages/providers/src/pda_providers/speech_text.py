"""Pure text helpers for TTS input and log-safe speech diagnostics.

Some speech engines reject emoji/pictograph input with HTTP 400. The filter
here is applied only to text sent to TTS providers; stored chat events and
rendered messages keep their original text. Diagnostics report lengths and
non-speech code points instead of conversation text (AGENTS.md 3.5).
"""

from __future__ import annotations

import unicodedata

_MAX_REPORTED_NON_SPEECH = 16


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
