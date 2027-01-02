"""Stable FileStorageProvider error codes (ADR-041)."""

from __future__ import annotations

from typing import Literal

FileStorageErrorCode = Literal[
    "not_found",
    "access_denied",
    "unavailable",
    "timeout",
    "invalid_key",
    "too_large",
    "root_unwritable",
]


class FileStorageError(Exception):
    """Provider failure carrying only a stable code, never secrets or paths."""

    def __init__(self, code: FileStorageErrorCode, retryable: bool = False) -> None:
        super().__init__(code)
        self.code: FileStorageErrorCode = code
        self.retryable = retryable
