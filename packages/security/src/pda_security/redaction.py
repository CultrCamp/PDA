"""Allowlist-based redaction for untrusted tool results."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from typing import cast

from pydantic import JsonValue


def _redact(value: object, allowed: frozenset[str]) -> object:
    if isinstance(value, Mapping):
        return {
            key: _redact(item, allowed)
            for key, item in value.items()
            if isinstance(key, str) and key in allowed
        }
    if isinstance(value, list):
        return [_redact(item, allowed) for item in value]
    if isinstance(value, tuple):
        return tuple(_redact(item, allowed) for item in value)
    return value


def redact_allowlisted[T](value: T, allowed_keys: Collection[str]) -> T:
    """Return a copy retaining only allowlisted keys at every nesting level."""
    allowed = frozenset(allowed_keys)
    return cast(T, _redact(value, allowed))


def redact_tool_result(
    result: Mapping[str, JsonValue], allowed_keys: Collection[str]
) -> dict[str, JsonValue]:
    """Redact a tool result without mutating the caller's mapping."""
    allowed = frozenset(allowed_keys)
    return cast(dict[str, JsonValue], _redact(result, allowed))
