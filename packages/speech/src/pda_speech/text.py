"""Speech text validation and lossless segment slicing (CSI-03)."""

from __future__ import annotations

import re

MAX_SPEECH_TEXT_CHARS = 4000
MAX_SEGMENT_CHARS = 300

_SENTENCE_BOUNDARY = re.compile(r"[.!?。！？](?:\s|$)")


def has_control_characters(text: str) -> bool:
    for character in text:
        code = ord(character)
        if code < 0x20 or code == 0x7F or 0xD800 <= code <= 0xDFFF:
            return True
    return False


def validate_speech_text(text: str) -> str:
    if not isinstance(text, str):
        raise TypeError("speech text must be a string")
    validated = text.strip()
    if not validated:
        raise ValueError("speech text must not be empty")
    if has_control_characters(validated):
        raise ValueError("speech text must not contain control characters")
    if len(validated) > MAX_SPEECH_TEXT_CHARS:
        raise ValueError(f"speech text exceeds {MAX_SPEECH_TEXT_CHARS} characters")
    return validated


def _split_long(text: str, start: int, end: int, segments: list[str]) -> None:
    cursor = start
    while end - cursor > MAX_SEGMENT_CHARS:
        limit = cursor + MAX_SEGMENT_CHARS
        break_at = text.rfind(" ", cursor + 1, limit + 1)
        cut = break_at + 1 if break_at > cursor else limit
        segments.append(text[cursor:cut])
        cursor = cut
    if cursor < end:
        segments.append(text[cursor:end])


def split_speech_segments(text: str) -> tuple[str, ...]:
    """Split validated text on sentence boundaries without changing any character."""
    if not text:
        raise ValueError("speech text must not be empty")
    segments: list[str] = []
    start = 0
    length = len(text)
    for match in _SENTENCE_BOUNDARY.finditer(text):
        end = match.end()
        if end <= start:
            continue
        if end - start > MAX_SEGMENT_CHARS:
            _split_long(text, start, end, segments)
        else:
            segments.append(text[start:end])
        start = end
    if start < length:
        _split_long(text, start, length, segments)
    return tuple(segments)
