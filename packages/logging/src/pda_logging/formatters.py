"""Console one-line and JSON Lines formatters for PDA logging (LOG-06).

The module is standard-library only and depends only on the logging core
(``pda_logging.schema`` and ``pda_logging.redaction``). Formatters never
mutate an :class:`~pda_logging.schema.EventEnvelope`; console timezone
conversion and ID shortening happen only in the rendered display string.

Console example::

    2026-12-31T00:00:00.000Z INFO chat chat.turn.finished outcome=ok \
duration_ms=142 reason=timeout trace=abc12345 turn=def67890 model=gpt-x

JSON Lines example (one line, exact ``ENVELOPE_FIELD_ORDER``)::

    {"schema_version":1,"timestamp":"2026-12-31T00:00:00Z","level":"info",\
"component":"chat","trace":{"trace_id":"abcdef1234567890"},"event":\
"chat.turn.finished","message":"","outcome":"ok","reason":null,\
"duration_ms":142,"fields":{"model":"gpt-x"}}

Formatting failures are isolated by :class:`SafeFormatter`, which emits a
single safe fallback line containing only the event name, component, and the
safe reason code ``logging_format_failed`` without calling the wrapped
formatter again.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pda_logging.redaction import (
    enforce_field_length,
    enforce_line_bytes,
    redact_sensitive_text,
    sanitize_control_chars,
    sanitize_fields,
)
from pda_logging.schema import ENVELOPE_FIELD_ORDER, EventEnvelope

__all__ = [
    "ConsoleFormatter",
    "ConsoleLayout",
    "JsonFormatter",
    "SafeFormatter",
]

_CONSOLE_TRACE_FIELDS: tuple[tuple[str, str], ...] = (
    ("trace_id", "trace"),
    ("turn_id", "turn"),
    ("job_id", "job"),
    ("request_id", "request"),
    ("span_id", "span"),
    ("tool_call_id", "tool_call"),
)

_FALLBACK_REASON = "logging_format_failed"


def _require_positive_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _safe_text(value: str, max_field_length: int) -> str:
    """Redact, neutralize control characters, and bound a text value."""

    sanitized = sanitize_control_chars(redact_sensitive_text(value))
    return enforce_field_length(sanitized, max_field_length)


def _is_bare_console_token(value: str) -> bool:
    return bool(value) and not any(
        character.isspace() or character in {'"', "\\"}
        for character in value
    )


def _format_console_value(value: Any, max_field_length: int) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(value)
    if isinstance(value, str):
        if _is_bare_console_token(value):
            rendered = value
        else:
            rendered = json.dumps(value, ensure_ascii=False)
        return enforce_field_length(rendered, max_field_length)
    rendered = json.dumps(
        value,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return enforce_field_length(rendered, max_field_length)


def _format_console_key(key: str) -> str:
    if _is_bare_console_token(key):
        return key
    return json.dumps(key, ensure_ascii=False)


def _display_timestamp(timestamp: str, zone: ZoneInfo | None) -> str:
    parsed = datetime.fromisoformat(timestamp)
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("timestamp must be timezone-aware UTC")
    if zone is None:
        return (
            parsed.astimezone(UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z")
        )
    return parsed.astimezone(zone).isoformat(timespec="milliseconds")


def _ordered_envelope_dict(values: Mapping[str, Any]) -> dict[str, Any]:
    return {key: values[key] for key in ENVELOPE_FIELD_ORDER if key in values}


def _shrink_for_json(value: str) -> str:
    if len(value) <= 32:
        return value
    return "<truncated>"


def _extract_envelope(record: logging.LogRecord) -> EventEnvelope:
    candidates = (
        getattr(record, "envelope", None),
        getattr(record, "pda_envelope", None),
        record.msg,
    )
    for candidate in candidates:
        if isinstance(candidate, EventEnvelope):
            return candidate
        if isinstance(candidate, Mapping):
            try:
                return EventEnvelope.from_dict(candidate)
            except (TypeError, ValueError):
                continue
    raise TypeError("LogRecord does not carry an EventEnvelope")


def _make_log_record(envelope: EventEnvelope) -> logging.LogRecord:
    record = logging.LogRecord(
        name=envelope.component,
        level=logging.INFO,
        pathname="",
        lineno=0,
        msg=envelope.event,
        args=(),
        exc_info=None,
    )
    record.__dict__["envelope"] = envelope
    record.__dict__["pda_envelope"] = envelope
    return record


def _fallback_text(envelope: object, attribute: str) -> str:
    value: object
    if isinstance(envelope, EventEnvelope):
        value = getattr(envelope, attribute)
    elif isinstance(envelope, Mapping):
        value = envelope.get(attribute)
    else:
        value = getattr(envelope, attribute, None)
    if not isinstance(value, str) or not value.strip():
        return "unknown"
    return _safe_text(value, 512)


def _safe_fallback_line(envelope: object) -> str:
    try:
        event = _fallback_text(envelope, "event")
        component = _fallback_text(envelope, "component")
        line = (
            f"event={_format_console_value(event, 512)} "
            f"component={_format_console_value(component, 512)} "
            f"reason={_FALLBACK_REASON}"
        )
        return sanitize_control_chars(line)
    except Exception:  # noqa: BLE001 - fallback must never raise
        return (
            "event=unknown component=unknown "
            f"reason={_FALLBACK_REASON}"
        )


@dataclass(frozen=True, slots=True)
class ConsoleLayout:
    """Display options for :class:`ConsoleFormatter`.

    ``timezone`` is an optional IANA timezone name (for example
    ``"Asia/Seoul"``) applied only to the displayed timestamp. The envelope's
    UTC ``timestamp`` is never modified. ``id_length`` shortens trace, turn,
    job, request, span, and tool-call IDs in console output only. JSON output
    keeps the full IDs and UTC timestamp.

    ``max_field_length`` bounds individual redacted values, and
    ``max_line_bytes`` bounds the final UTF-8 line. ``include_message`` adds a
    concise, redacted ``message=`` token only when the message is non-empty.
    """

    timezone: str | None = None
    id_length: int = 8
    max_field_length: int = 2048
    max_line_bytes: int = 16384
    include_message: bool = False

    def __post_init__(self) -> None:
        if self.timezone is not None:
            if not isinstance(self.timezone, str) or not self.timezone.strip():
                raise ValueError("timezone must be a non-empty IANA name or None")
            try:
                ZoneInfo(self.timezone)
            except (ZoneInfoNotFoundError, ValueError):
                raise ValueError(f"unknown timezone: {self.timezone!r}") from None
        _require_positive_int("id_length", self.id_length)
        _require_positive_int("max_field_length", self.max_field_length)
        _require_positive_int("max_line_bytes", self.max_line_bytes)
        if not isinstance(self.include_message, bool):
            raise TypeError("include_message must be a boolean")


class _EnvelopeFormatter(logging.Formatter):
    """Base adapter for standard ``logging`` handlers carrying an envelope."""

    def format_envelope(self, envelope: EventEnvelope) -> str:
        raise NotImplementedError

    def format(self, record: logging.LogRecord) -> str:
        return self.format_envelope(_extract_envelope(record))


class ConsoleFormatter(_EnvelopeFormatter):
    """Render an :class:`EventEnvelope` as exactly one human-readable line.

    The default layout emits::

        2026-12-31T00:00:00.000Z INFO chat chat.turn.finished outcome=ok \
duration_ms=142 reason=timeout trace=abc12345 turn=def67890 model=gpt-x

Optional layout overrides can be supplied directly (for example
``ConsoleFormatter(timezone="Asia/Seoul")``) or through a
:class:`ConsoleLayout`. A ``logging.LogRecord`` carrying an ``envelope`` or
``pda_envelope`` attribute (or an envelope as ``record.msg``) is accepted by
the inherited ``format(record)`` adapter.
    """

    def __init__(
        self,
        layout: ConsoleLayout | None = None,
        *,
        timezone: str | None = None,
        id_length: int | None = None,
        max_field_length: int | None = None,
        max_line_bytes: int | None = None,
        include_message: bool | None = None,
    ) -> None:
        super().__init__()
        if layout is not None and not isinstance(layout, ConsoleLayout):
            raise TypeError("layout must be a ConsoleLayout or None")
        base = layout or ConsoleLayout()
        changes: dict[str, Any] = {}
        if timezone is not None:
            changes["timezone"] = timezone
        if id_length is not None:
            changes["id_length"] = id_length
        if max_field_length is not None:
            changes["max_field_length"] = max_field_length
        if max_line_bytes is not None:
            changes["max_line_bytes"] = max_line_bytes
        if include_message is not None:
            changes["include_message"] = include_message
        self._layout = replace(base, **changes) if changes else base
        self._zone = (
            None
            if self._layout.timezone is None
            else ZoneInfo(self._layout.timezone)
        )

    @property
    def layout(self) -> ConsoleLayout:
        return self._layout

    def _trace_tokens(self, trace: Mapping[str, Any] | None) -> list[str]:
        if trace is None:
            return []
        tokens: list[str] = []
        max_length = self._layout.max_field_length
        for source_key, label in _CONSOLE_TRACE_FIELDS:
            value = trace.get(source_key)
            if not isinstance(value, str) or not value:
                continue
            safe = _safe_text(value, max_length)
            if not safe:
                continue
            shortened = (
                safe[: self._layout.id_length]
                if len(safe) > self._layout.id_length
                else safe
            )
            tokens.append(
                f"{label}={_format_console_value(shortened, max_length)}"
            )
        return tokens

    def format_envelope(self, envelope: EventEnvelope) -> str:
        if not isinstance(envelope, EventEnvelope):
            raise TypeError("envelope must be an EventEnvelope")
        layout = self._layout
        max_length = layout.max_field_length
        timestamp = _display_timestamp(envelope.timestamp, self._zone)
        level = envelope.level.value.upper()
        component = _safe_text(envelope.component, max_length)
        event = _safe_text(envelope.event, max_length)
        outcome = _safe_text(envelope.outcome, max_length)
        reason: str | None = None
        if envelope.reason is not None:
            reason = _safe_text(envelope.reason, max_length)

        parts: list[str] = [
            timestamp,
            level,
            _format_console_value(component, max_length),
            _format_console_value(event, max_length),
            f"outcome={_format_console_value(outcome, max_length)}",
        ]
        if envelope.duration_ms is not None:
            parts.append(f"duration_ms={envelope.duration_ms}")
        if reason:
            parts.append(f"reason={_format_console_value(reason, max_length)}")
        parts.extend(self._trace_tokens(envelope.trace))

        sanitized_fields = sanitize_fields(
            envelope.fields,
            max_field_length=max_length,
        )
        for key in sorted(sanitized_fields):
            safe_key = _safe_text(key, max_length)
            if not safe_key:
                continue
            rendered = _format_console_value(
                sanitized_fields[key],
                max_length,
            )
            parts.append(f"{_format_console_key(safe_key)}={rendered}")

        if layout.include_message:
            message = _safe_text(envelope.message, max_length).strip()
            if message:
                parts.append(
                    f"message={_format_console_value(message, max_length)}"
                )

        line = sanitize_control_chars(" ".join(parts))
        summary_parts: list[str] = [
            timestamp,
            level,
            _format_console_value(component, max_length),
            _format_console_value(event, max_length),
            f"outcome={_format_console_value(outcome, max_length)}",
        ]
        if reason:
            summary_parts.append(
                f"reason={_format_console_value(reason, max_length)}"
            )
        summary = sanitize_control_chars(" ".join(summary_parts))
        return enforce_line_bytes(
            line,
            layout.max_line_bytes,
            fallback_summary=summary,
        )


class JsonFormatter(_EnvelopeFormatter):
    """Render an :class:`EventEnvelope` as exactly one JSON Lines object.

    The output preserves the exact ``ENVELOPE_FIELD_ORDER``, keeps the full
    trace IDs, and always emits the envelope's UTC ``timestamp``. Values are
    redacted and bounded before serialization. If the full object exceeds
    ``max_line_bytes``, a valid one-line JSON summary is emitted instead; the
    JSON text is never sliced mid-object.

    Example::

        {"schema_version":1,"timestamp":"2026-12-31T00:00:00Z",\
"level":"info","component":"chat","trace":{"trace_id":\
"abcdef1234567890"},"event":"chat.turn.finished","message":"",\
"outcome":"ok","reason":null,"duration_ms":142,"fields":{"model":"gpt-x"}}
    """

    def __init__(
        self,
        layout: ConsoleLayout | None = None,
        *,
        max_field_length: int | None = None,
        max_line_bytes: int | None = None,
    ) -> None:
        super().__init__()
        if layout is not None and not isinstance(layout, ConsoleLayout):
            raise TypeError("layout must be a ConsoleLayout or None")
        base = layout or ConsoleLayout()
        self._max_field_length = (
            base.max_field_length
            if max_field_length is None
            else _require_positive_int("max_field_length", max_field_length)
        )
        self._max_line_bytes = (
            base.max_line_bytes
            if max_line_bytes is None
            else _require_positive_int("max_line_bytes", max_line_bytes)
        )

    @property
    def max_field_length(self) -> int:
        return self._max_field_length

    @property
    def max_line_bytes(self) -> int:
        return self._max_line_bytes

    def _envelope_dict(self, envelope: EventEnvelope) -> dict[str, Any]:
        max_length = self._max_field_length
        trace = (
            None
            if envelope.trace is None
            else sanitize_fields(
                envelope.trace,
                max_field_length=max_length,
            )
        )
        return {
            "schema_version": envelope.schema_version,
            "timestamp": envelope.timestamp,
            "level": envelope.level.value,
            "component": _safe_text(envelope.component, max_length),
            "trace": trace,
            "event": _safe_text(envelope.event, max_length),
            "message": _safe_text(envelope.message, max_length),
            "outcome": _safe_text(envelope.outcome, max_length),
            "reason": (
                None
                if envelope.reason is None
                else _safe_text(envelope.reason, max_length)
            ),
            "duration_ms": envelope.duration_ms,
            "fields": sanitize_fields(
                envelope.fields,
                max_field_length=max_length,
            ),
        }

    def _fallback_json(self, envelope: EventEnvelope) -> str:
        max_length = self._max_field_length
        component = _safe_text(envelope.component, max_length)
        event = _safe_text(envelope.event, max_length)
        outcome = _safe_text(envelope.outcome, max_length)
        reason = (
            None
            if envelope.reason is None
            else _safe_text(envelope.reason, max_length)
        )

        full_summary: dict[str, Any] = {
            "schema_version": envelope.schema_version,
            "timestamp": envelope.timestamp,
            "level": envelope.level.value,
            "component": component,
            "trace": None,
            "event": event,
            "message": "",
            "outcome": outcome,
            "reason": reason,
            "duration_ms": envelope.duration_ms,
            "fields": {"line_truncated": True},
        }

        short_component = _shrink_for_json(component)
        short_event = _shrink_for_json(event)
        short_outcome = _shrink_for_json(outcome)
        short_reason = None if reason is None else _shrink_for_json(reason)

        candidates: list[dict[str, Any]] = [
            _ordered_envelope_dict(full_summary)
        ]

        no_optional = dict(full_summary)
        no_optional["reason"] = None
        no_optional["duration_ms"] = None
        candidates.append(_ordered_envelope_dict(no_optional))

        shrunk_all = dict(full_summary)
        shrunk_all.update(
            {
                "component": short_component,
                "event": short_event,
                "outcome": short_outcome,
                "reason": short_reason,
                "duration_ms": None,
            }
        )
        candidates.append(_ordered_envelope_dict(shrunk_all))

        core: dict[str, Any] = {
            "schema_version": envelope.schema_version,
            "timestamp": envelope.timestamp,
            "level": envelope.level.value,
            "component": short_component,
            "event": short_event,
            "outcome": short_outcome,
            "reason": short_reason,
            "fields": {"line_truncated": True},
        }
        candidates.append(_ordered_envelope_dict(core))

        core_without_fields = dict(core)
        core_without_fields.pop("fields", None)
        candidates.append(_ordered_envelope_dict(core_without_fields))

        minimal: dict[str, Any] = {
            "component": short_component,
            "event": short_event,
            "reason": short_reason,
        }
        candidates.append(_ordered_envelope_dict(minimal))

        component_event: dict[str, Any] = {
            "component": short_component,
            "event": short_event,
        }
        candidates.append(_ordered_envelope_dict(component_event))

        candidates.append(_ordered_envelope_dict({"event": short_event}))
        candidates.append({})

        for candidate in candidates:
            line = json.dumps(
                candidate,
                ensure_ascii=False,
                separators=(",", ":"),
            )
            if len(line.encode("utf-8")) <= self._max_line_bytes:
                return line
        raise ValueError("max_line_bytes is too small for a valid JSON log line")

    def format_envelope(self, envelope: EventEnvelope) -> str:
        if not isinstance(envelope, EventEnvelope):
            raise TypeError("envelope must be an EventEnvelope")
        line = json.dumps(
            self._envelope_dict(envelope),
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if len(line.encode("utf-8")) <= self._max_line_bytes:
            return line
        return self._fallback_json(envelope)


class SafeFormatter(logging.Formatter):
    """Isolate formatting and serialization failures from the caller.

    Any formatter with ``format_envelope(envelope)``, a standard
    ``logging.Formatter``, or a plain callable accepting an envelope can be
    wrapped. When formatting raises or returns a non-string, the failure is
    counted thread-safely and a single safe fallback line is returned::

        event=chat.turn.finished component=chat reason=logging_format_failed

    The fallback never calls the wrapped formatter again, so a failing
    formatter cannot create a logging loop.
    """

    def __init__(self, formatter: Any) -> None:
        super().__init__()
        self._formatter = formatter
        self._lock = threading.Lock()
        self._failure_count = 0

    @property
    def formatter(self) -> Any:
        return self._formatter

    @property
    def failure_count(self) -> int:
        with self._lock:
            return self._failure_count

    def _record_failure(self) -> None:
        with self._lock:
            self._failure_count += 1

    def _invoke(self, envelope: EventEnvelope) -> object:
        formatter = self._formatter
        format_envelope = getattr(formatter, "format_envelope", None)
        if callable(format_envelope):
            return format_envelope(envelope)
        if isinstance(formatter, logging.Formatter):
            return formatter.format(_make_log_record(envelope))
        if callable(formatter):
            callable_formatter = cast(
                Callable[[EventEnvelope], object],
                formatter,
            )
            return callable_formatter(envelope)
        raise TypeError(
            "wrapped formatter must be callable or provide format_envelope"
        )

    def format_envelope(self, envelope: EventEnvelope) -> str:
        try:
            result = self._invoke(envelope)
        except Exception:  # noqa: BLE001 - isolate all formatter failures
            self._record_failure()
            return _safe_fallback_line(envelope)
        if not isinstance(result, str):
            self._record_failure()
            return _safe_fallback_line(envelope)
        return result

    def format(self, record: logging.LogRecord) -> str:
        try:
            envelope = _extract_envelope(record)
        except Exception:  # noqa: BLE001 - isolate all record failures
            self._record_failure()
            return _safe_fallback_line(record)
        return self.format_envelope(envelope)
