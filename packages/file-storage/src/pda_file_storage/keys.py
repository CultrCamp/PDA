"""Opaque FileStorageProvider key validation (ADR-041)."""

from __future__ import annotations

import unicodedata

from pda_file_storage.errors import FileStorageError

MAX_KEY_LENGTH = 1024
MAX_SEGMENT_LENGTH = 255

_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{index}" for index in range(1, 10)),
        *(f"LPT{index}" for index in range(1, 10)),
    }
)


def _reject_windows_unsafe_segment(segment: str) -> None:
    if ":" in segment:
        raise FileStorageError("invalid_key")
    if segment.endswith((".", " ")):
        raise FileStorageError("invalid_key")
    if segment.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        raise FileStorageError("invalid_key")


def validate_key(key: str) -> tuple[str, ...]:
    """Validate an opaque relative key and return its path segments.

    Keys are server-generated relative strings. Leading ``/``, empty segments,
    ``.`` or ``..``, backslashes, drive prefixes, colons (including NTFS
    alternate data streams), control characters, segments ending in ``.`` or a
    space, Windows reserved device names and oversized keys or segments are
    rejected with ``invalid_key``.
    """
    if not isinstance(key, str) or not key:
        raise FileStorageError("invalid_key")
    if len(key) > MAX_KEY_LENGTH:
        raise FileStorageError("invalid_key")
    if key.startswith("/") or key.endswith("/"):
        raise FileStorageError("invalid_key")
    if "\\" in key:
        raise FileStorageError("invalid_key")
    if any(unicodedata.category(char) == "Cc" for char in key):
        raise FileStorageError("invalid_key")
    segments = tuple(key.split("/"))
    for segment in segments:
        if not segment or segment in (".", ".."):
            raise FileStorageError("invalid_key")
        if len(segment) > MAX_SEGMENT_LENGTH:
            raise FileStorageError("invalid_key")
        _reject_windows_unsafe_segment(segment)
    return segments
