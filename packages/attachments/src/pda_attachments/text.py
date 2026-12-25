"""Text normalization shared by all extractors."""

from __future__ import annotations

_ALLOWED_WHITESPACE = frozenset("\t\n\r\f")


def clean_text(text: str, max_chars: int) -> str:
    """Normalize newlines, drop control characters and cap the stored text."""
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    normalized = "".join(
        ch
        for ch in normalized
        if ch in _ALLOWED_WHITESPACE or (ord(ch) >= 32 and ord(ch) != 127)
    )
    return normalized[:max_chars]
