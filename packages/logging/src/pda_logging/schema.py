"""Fixed structured event envelope contract for PDA logging (LOG-02).

Every structured log event shares the ``EventEnvelope`` schema. The field
order in :data:`ENVELOPE_FIELD_ORDER` is a serialization contract used by the
console and JSON formatters as well as tests; it must not be reordered or
extended arbitrarily. Bump :data:`SCHEMA_VERSION` only when the envelope
structure itself changes.

``message`` and ``reason`` must never contain raw user text, absolute file
paths, URLs, headers, secrets, or external exception strings. Express causes
through stable ``reason`` codes and allow-listed structured ``fields`` values.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

__all__ = [
    "ENVELOPE_FIELD_ORDER",
    "SCHEMA_VERSION",
    "EventEnvelope",
    "LogLevel",
    "format_utc_timestamp",
    "normalize_level",
    "parse_level",
    "validate_utc_timestamp",
]

SCHEMA_VERSION: int = 1

ENVELOPE_FIELD_ORDER: tuple[str, ...] = (
    "schema_version",
    "timestamp",
    "level",
    "component",
    "trace",
    "event",
    "message",
    "outcome",
    "reason",
    "duration_ms",
    "fields",
)

_REQUIRED_ENVELOPE_FIELDS: tuple[str, ...] = (
    "timestamp",
    "level",
    "component",
    "event",
    "message",
    "outcome",
)


class LogLevel(StrEnum):
    """Supported structured log levels, ordered from most to least verbose."""

    TRACE = "trace"
    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


def parse_level(value: str | LogLevel) -> LogLevel:
    """Return the exact :class:`LogLevel` for ``value`` or raise ``ValueError``.

    Strings are matched case-insensitively, but only the five supported level
    names are accepted. Unsupported values and non-string types are rejected.
    """

    if isinstance(value, LogLevel):
        return value
    if not isinstance(value, str):
        raise ValueError(f"unsupported log level: {value!r}")  # noqa: TRY004
    try:
        return LogLevel(value.lower())
    except ValueError:
        raise ValueError(f"unsupported log level: {value!r}") from None


def normalize_level(
    value: str | LogLevel | None,
    default: LogLevel = LogLevel.INFO,
) -> LogLevel:
    """Normalize runtime/config level input, falling back to ``default``.

    Missing or unsupported values are safe to pass here; they resolve to
    ``default`` instead of failing logging setup.
    """

    if value is None:
        return default
    try:
        return parse_level(value)
    except ValueError:
        return default


def format_utc_timestamp(dt: datetime | None = None) -> str:
    """Format a timezone-aware UTC ISO 8601 timestamp ending in ``Z``.

    ``None`` uses the current UTC time. Naive datetimes are rejected and aware
    non-UTC datetimes are converted to UTC.
    """

    if dt is None:
        dt = datetime.now(UTC)
    elif dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware")
    utc_dt = dt.astimezone(UTC)
    return utc_dt.isoformat().replace("+00:00", "Z")


def validate_utc_timestamp(value: str) -> str:
    """Validate and return an ISO 8601 timestamp with a UTC offset.

    Accepts ``Z`` and ``+00:00`` UTC offsets. Naive timestamps, invalid ISO
    8601 strings, and non-UTC offsets are rejected with ``ValueError``.
    """

    if not isinstance(value, str):
        raise ValueError("timestamp must be a string")  # noqa: TRY004
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("timestamp must be a valid ISO 8601 string") from None
    offset = parsed.utcoffset()
    if parsed.tzinfo is None or offset is None or offset != timedelta(0):
        raise ValueError("timestamp must be timezone-aware UTC")
    return value


def _require_non_empty_str(name: str, value: object) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")


def _copy_str_key_mapping(name: str, value: object) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a mapping with string keys")  # noqa: TRY004
    copied: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise ValueError(f"{name} keys must be strings")  # noqa: TRY004
        copied[key] = item
    return copied


@dataclass(frozen=True, slots=True, kw_only=True)
class EventEnvelope:
    """Immutable structured log event with a fixed field order.

    Field order is exactly :data:`ENVELOPE_FIELD_ORDER` and is preserved by
    :meth:`to_dict` and :meth:`to_json`. Never reorder fields or add arbitrary
    ``extra`` keys. :data:`SCHEMA_VERSION` is bumped only when the envelope
    structure changes; event names and allowed ``fields`` schemas are owned by
    consuming modules.

    ``message`` is a short human-readable summary and ``reason`` is a stable
    error/suppression code. Neither may contain raw user text, absolute file
    paths, URLs, headers, secrets, or external exception strings. Express
    causes through stable codes and allow-listed structured ``fields`` values.
    """

    schema_version: int = SCHEMA_VERSION
    timestamp: str
    level: LogLevel
    component: str
    trace: dict[str, Any] | None = None
    event: str
    message: str
    outcome: str
    reason: str | None = None
    duration_ms: int | None = None
    fields: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        version = self.schema_version
        if isinstance(version, bool) or not isinstance(version, int):
            raise ValueError("schema_version must be an integer")  # noqa: TRY004
        if version != SCHEMA_VERSION:
            raise ValueError(f"unsupported schema_version: {version}")

        validate_utc_timestamp(self.timestamp)

        object.__setattr__(self, "level", parse_level(self.level))

        _require_non_empty_str("component", self.component)
        _require_non_empty_str("event", self.event)
        _require_non_empty_str("outcome", self.outcome)

        if not isinstance(self.message, str):
            raise ValueError("message must be a string")  # noqa: TRY004
        if self.reason is not None and not isinstance(self.reason, str):
            raise ValueError("reason must be a string or None")

        if self.trace is not None:
            object.__setattr__(
                self,
                "trace",
                _copy_str_key_mapping("trace", self.trace),
            )

        duration = self.duration_ms
        if duration is not None:
            if isinstance(duration, bool) or not isinstance(duration, int):
                raise ValueError("duration_ms must be an integer or None")
            if duration < 0:
                raise ValueError("duration_ms must be non-negative")

        object.__setattr__(
            self,
            "fields",
            _copy_str_key_mapping("fields", self.fields),
        )

    def to_dict(self) -> dict[str, Any]:
        """Return the envelope as a plain dict in the fixed field order."""

        return {
            "schema_version": self.schema_version,
            "timestamp": self.timestamp,
            "level": self.level.value,
            "component": self.component,
            "trace": None if self.trace is None else dict(self.trace),
            "event": self.event,
            "message": self.message,
            "outcome": self.outcome,
            "reason": self.reason,
            "duration_ms": self.duration_ms,
            "fields": dict(self.fields),
        }

    def to_json(self) -> str:
        """Serialize to a single-line JSON object in the fixed field order."""

        return json.dumps(
            self.to_dict(),
            ensure_ascii=False,
            separators=(",", ":"),
        )

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> EventEnvelope:
        """Build an envelope from a mapping, rejecting extra or missing keys."""

        if not isinstance(data, Mapping):
            raise ValueError("envelope data must be a mapping")  # noqa: TRY004

        for key in data:
            if not isinstance(key, str):
                raise ValueError("envelope keys must be strings")  # noqa: TRY004

        allowed = set(ENVELOPE_FIELD_ORDER)
        unknown = sorted(key for key in data if key not in allowed)
        if unknown:
            raise ValueError(f"unknown envelope fields: {', '.join(unknown)}")

        missing = [name for name in _REQUIRED_ENVELOPE_FIELDS if name not in data]
        if missing:
            raise ValueError(f"missing envelope fields: {', '.join(missing)}")

        return cls(
            schema_version=data.get("schema_version", SCHEMA_VERSION),
            timestamp=data["timestamp"],
            level=data["level"],
            component=data["component"],
            trace=data.get("trace"),
            event=data["event"],
            message=data["message"],
            outcome=data["outcome"],
            reason=data.get("reason"),
            duration_ms=data.get("duration_ms"),
            fields=data.get("fields", {}),
        )
