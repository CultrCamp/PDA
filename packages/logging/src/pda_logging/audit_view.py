"""Read-only unified audit/operational-log view (LOG-17).

This module is standard-library only and imports only from ``pda_logging``.
It implements :class:`LoggingAuditView`, the query-time read model described by
the logging overhaul specification §17:

* No new integrated audit table is created. Existing audit tables
  (``auth_audit``, ``provider_audit``, ``tool_audit``, ``notification_audit``)
  are read through :class:`AuditReaderProtocol`.
* Operational logs come from a configured JSON Lines file when it is readable,
  otherwise from a bounded :class:`OperationalLogRingBuffer` when one is
  provided. When neither source is available the view returns audit records
  only, with ``operational_log_unavailable=True`` and
  ``operational_log_source="unavailable"``.
* Correlation happens at query time through ``trace_id``, ``job_id``,
  ``request_id`` and/or ``tool_call_id``. A record or event matches when any
  supplied identifier equals the corresponding identifier on it.
* The view is strictly read-only: it exposes only :meth:`LoggingAuditView.query`
  and provides no write, replay, reconcile, delete, backfill or policy-mutation
  methods.
* Operational log data read from disk or stored in the ring buffer is
  sanitized with the logging redaction layer before it is returned. Malformed
  JSON Lines entries are skipped without failing the query, and a missing or
  unreadable operational log file never raises.
"""

from __future__ import annotations

import json
import re
import threading
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pda_logging.logging_audit import AuditRecord
from pda_logging.redaction import sanitize_control_chars, sanitize_fields
from pda_logging.schema import EventEnvelope, parse_level

__all__ = [
    "AUDIT_TABLES",
    "KNOWN_LOG_COMPONENTS",
    "AuditReaderProtocol",
    "LoggingAuditView",
    "LoggingAuditViewResult",
    "OperationalLogQueryResult",
    "OperationalLogRingBuffer",
    "query_operational_logs",
]

KNOWN_LOG_COMPONENTS: tuple[str, ...] = (
    "api",
    "audit",
    "chat",
    "config",
    "deletion",
    "emotion",
    "ephemeral",
    "gateway",
    "memory",
    "notification",
    "personality",
    "provider",
    "reply_format",
    "retention",
    "server",
    "speech",
    "stream",
    "tool",
    "widget",
    "worker",
)

_LOG_COMPONENT_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_DEFAULT_MAX_SCAN_LINES = 5000
_TAIL_READ_CHUNK_BYTES = 64 * 1024
_TAIL_READ_MAX_BYTES = 8 * 1024 * 1024

AUDIT_TABLES: tuple[str, ...] = (
    "auth_audit",
    "provider_audit",
    "tool_audit",
    "notification_audit",
)

_CORRELATION_KEYS: tuple[str, ...] = (
    "trace_id",
    "job_id",
    "request_id",
    "tool_call_id",
)

OperationalLogSource = Literal["jsonl_file", "ring_buffer", "unavailable"]


def _require_optional_non_empty_str(name: str, value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string or None")
    return value


def _normalize_query(
    *,
    trace_id: str | None,
    job_id: str | None,
    request_id: str | None,
    tool_call_id: str | None,
) -> dict[str, str]:
    raw: dict[str, object] = {
        "trace_id": trace_id,
        "job_id": job_id,
        "request_id": request_id,
        "tool_call_id": tool_call_id,
    }
    query: dict[str, str] = {}
    for key in _CORRELATION_KEYS:
        value = _require_optional_non_empty_str(key, raw[key])
        if value is not None:
            query[key] = value
    if not query:
        raise ValueError("at least one correlation id is required")
    return query


@runtime_checkable
class AuditReaderProtocol(Protocol):
    """Read-only audit table reader contract.

    Implementations query the existing append-only audit tables and return
    :class:`AuditRecord` rows. They may return a flat sequence or a mapping of
    table name (``auth_audit``, ``provider_audit``, ``tool_audit``,
    ``notification_audit``) to records. This protocol intentionally exposes no
    write, replay, reconcile, delete or policy-mutation operations.
    """

    def query_audits(
        self,
        *,
        trace_id: str | None = None,
        job_id: str | None = None,
        request_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> Sequence[AuditRecord] | Mapping[str, Sequence[AuditRecord]]:
        """Return audit records matching any supplied correlation id."""


class OperationalLogRingBuffer:
    """Bounded, thread-safe in-memory buffer for operational log events.

    Each appended envelope or mapping is sanitized with the logging redaction
    layer and stored as an independent dict snapshot. The buffer never holds
    more than ``maxlen`` entries; appending past the limit evicts the oldest
    entry. This is the fallback source used by :class:`LoggingAuditView` when
    no operational JSON Lines file is configured.
    """

    def __init__(self, maxlen: int = 1000) -> None:
        if isinstance(maxlen, bool) or not isinstance(maxlen, int) or maxlen < 1:
            raise ValueError("maxlen must be a positive integer")
        self._maxlen = maxlen
        self._lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=maxlen)

    @property
    def maxlen(self) -> int:
        """Configured maximum number of retained events."""

        return self._maxlen

    def append(self, envelope_or_dict: EventEnvelope | Mapping[str, Any]) -> None:
        """Sanitize and append one envelope or event mapping."""

        if isinstance(envelope_or_dict, EventEnvelope):
            raw: Mapping[str, Any] = envelope_or_dict.to_dict()
        elif isinstance(envelope_or_dict, Mapping):
            raw = envelope_or_dict
        else:
            raise TypeError(
                "envelope_or_dict must be an EventEnvelope or mapping"
            )
        sanitized = _sanitize_event(raw)
        with self._lock:
            self._events.append(sanitized)

    def write(self, envelope: EventEnvelope) -> None:
        """LogSink-compatible entry point used by ``LoggingRuntimeConfig``.

        The runtime dispatches structured :class:`EventEnvelope` objects to
        ``extra_sinks`` through :meth:`LogSink.write`, so the buffer can be
        registered directly without an adapter.
        """

        self.append(envelope)

    def snapshot(self) -> list[dict[str, Any]]:
        """Return a fresh, mutation-isolated list of sanitized event dicts."""

        with self._lock:
            events = list(self._events)
        return [deepcopy(event) for event in events]

    def clear(self) -> None:
        """Remove all buffered events."""

        with self._lock:
            self._events.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._events)


@dataclass(frozen=True, slots=True)
class LoggingAuditViewResult:
    """Result of one :meth:`LoggingAuditView.query` call.

    ``operational_log_source`` records which operational log source was used:
    ``"jsonl_file"``, ``"ring_buffer"`` or ``"unavailable"``.
    ``operational_log_unavailable`` is ``True`` only when neither a readable
    JSON Lines file nor a ring buffer fallback was available; in that case
    ``operational_events`` is empty and the audit records are still returned.
    """

    audits: tuple[AuditRecord, ...]
    operational_events: tuple[dict[str, Any], ...]
    operational_log_unavailable: bool
    operational_log_source: Literal[
        "jsonl_file", "ring_buffer", "unavailable"
    ]
    query: dict[str, str]


def _collect_audit_records(
    raw: Sequence[AuditRecord] | Mapping[str, Sequence[AuditRecord]],
) -> list[AuditRecord]:
    if isinstance(raw, Mapping):
        records: list[AuditRecord] = []
        for table in AUDIT_TABLES:
            table_records = raw.get(table)
            if table_records is not None:
                records.extend(table_records)
        return records
    return list(raw)


def _audit_record_matches(record: AuditRecord, query: Mapping[str, str]) -> bool:
    return any(
        getattr(record, key, None) == value for key, value in query.items()
    )


def _event_matches(event: Mapping[str, Any], query: Mapping[str, str]) -> bool:
    trace = event.get("trace")
    fields = event.get("fields")
    for key, value in query.items():
        if event.get(key) == value:
            return True
        if isinstance(trace, Mapping) and trace.get(key) == value:
            return True
        if isinstance(fields, Mapping) and fields.get(key) == value:
            return True
    return False


def _sanitize_event(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Sanitize an operational event while keeping correlation ids matchable.

    ``sanitize_fields`` treats opaque mixed-case alphanumeric identifiers such
    as ``dZ4qLm8pR2vXnT7bK9wYa1Cd`` as Base64 blobs and replaces them. Trace
    correlation ids are not secrets, so they are restored from the raw event
    after redaction with only control-character neutralization applied. This
    keeps events queryable by the identifiers they were logged with.
    """

    sanitized = sanitize_fields(raw)
    raw_trace = raw.get("trace")
    sanitized_trace = sanitized.get("trace")
    if isinstance(raw_trace, Mapping) and isinstance(sanitized_trace, dict):
        for key in _CORRELATION_KEYS:
            value = raw_trace.get(key)
            if isinstance(value, str):
                sanitized_trace[key] = sanitize_control_chars(value)
    return sanitized


class LoggingAuditView:
    """Read-only query-time join of audit tables and operational logs.

    The view never writes, replays, reconciles, deletes or mutates policy. It
    only reads audit records through :class:`AuditReaderProtocol` and
    operational events from the configured JSON Lines file or bounded ring
    buffer. See the module docstring for the degradation and sanitization
    contract.
    """

    def __init__(
        self,
        audit_reader: AuditReaderProtocol | None = None,
        operational_log_file: str | Path | None = None,
        *,
        ring_buffer: OperationalLogRingBuffer | None = None,
    ) -> None:
        if audit_reader is not None and not isinstance(
            audit_reader, AuditReaderProtocol
        ):
            raise TypeError("audit_reader must implement query_audits")
        if operational_log_file is not None and not isinstance(
            operational_log_file, (str, Path)
        ):
            raise TypeError(
                "operational_log_file must be a string, Path or None"
            )
        if ring_buffer is not None and not isinstance(
            ring_buffer, OperationalLogRingBuffer
        ):
            raise TypeError(
                "ring_buffer must be an OperationalLogRingBuffer or None"
            )
        self._audit_reader = audit_reader
        self._operational_log_file = (
            None
            if operational_log_file is None
            else Path(operational_log_file)
        )
        self._ring_buffer = ring_buffer

    def query(
        self,
        *,
        trace_id: str | None = None,
        job_id: str | None = None,
        request_id: str | None = None,
        tool_call_id: str | None = None,
    ) -> LoggingAuditViewResult:
        """Join audit records and operational events by correlation ids.

        At least one correlation id is required. Audit records and operational
        events match when any supplied id equals the corresponding id on the
        record or event.
        """

        query = _normalize_query(
            trace_id=trace_id,
            job_id=job_id,
            request_id=request_id,
            tool_call_id=tool_call_id,
        )
        audits = self._read_audits(query)
        events, unavailable, source = self._read_operational_events(query)
        return LoggingAuditViewResult(
            audits=audits,
            operational_events=events,
            operational_log_unavailable=unavailable,
            operational_log_source=source,
            query=dict(query),
        )

    def _read_audits(self, query: Mapping[str, str]) -> tuple[AuditRecord, ...]:
        if self._audit_reader is None:
            return ()
        raw = self._audit_reader.query_audits(
            trace_id=query.get("trace_id"),
            job_id=query.get("job_id"),
            request_id=query.get("request_id"),
            tool_call_id=query.get("tool_call_id"),
        )
        records = _collect_audit_records(raw)
        return tuple(
            record
            for record in records
            if _audit_record_matches(record, query)
        )

    def _read_operational_events(
        self,
        query: Mapping[str, str],
    ) -> tuple[tuple[dict[str, Any], ...], bool, OperationalLogSource]:
        if self._operational_log_file is not None:
            file_events = self._read_jsonl_file()
            if file_events is not None:
                return (
                    tuple(
                        _sanitize_event(event)
                        for event in file_events
                        if _event_matches(event, query)
                    ),
                    False,
                    "jsonl_file",
                )
        if self._ring_buffer is not None:
            return (
                tuple(
                    event
                    for event in self._ring_buffer.snapshot()
                    if _event_matches(event, query)
                ),
                False,
                "ring_buffer",
            )
        return (), True, "unavailable"

    def _read_jsonl_file(self) -> list[dict[str, Any]] | None:
        path = self._operational_log_file
        if path is None:
            return None
        events: list[dict[str, Any]] = []
        try:
            with path.open(
                "r", encoding="utf-8", errors="replace"
            ) as handle:
                for raw_line in handle:
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        parsed = json.loads(line)
                    except (json.JSONDecodeError, ValueError, RecursionError):
                        continue
                    if not isinstance(parsed, dict):
                        continue
                    events.append(
                        {
                            key: value
                            for key, value in parsed.items()
                            if isinstance(key, str)
                        }
                    )
        except (OSError, UnicodeError):
            return None
        return events


@dataclass(frozen=True, slots=True)
class OperationalLogQueryResult:
    """Result of one :func:`query_operational_logs` call.

    ``items`` are sanitized event mappings ordered newest-first.
    ``next_cursor`` is an opaque integer offset for the next page, or ``None``
    when there are no more matching events. ``components`` is the normalized
    component filter that was applied (empty means every component), and
    ``known_components`` is the fixed allow-list used by the log viewer.
    """

    items: tuple[dict[str, Any], ...]
    next_cursor: int | None
    source: OperationalLogSource
    unavailable: bool
    components: list[str]
    known_components: list[str]


def _normalize_components(components: Iterable[str] | str | None) -> list[str]:
    if components is None:
        return []
    if isinstance(components, str):
        raw: Iterable[str] = (components,)
    elif isinstance(components, Iterable):
        raw = components
    else:
        raise TypeError("components must be a sequence of component names or None")
    normalized: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise TypeError("component names must be strings")
        value = item.strip()
        if not _LOG_COMPONENT_PATTERN.fullmatch(value):
            raise ValueError(f"invalid log component: {item!r}")
        if value not in normalized:
            normalized.append(value)
    return normalized


def _normalize_levels(levels: Iterable[str] | str | None) -> list[str]:
    if levels is None:
        return []
    if isinstance(levels, str):
        raw: Iterable[str] = (levels,)
    elif isinstance(levels, Iterable):
        raw = levels
    else:
        raise TypeError("levels must be a sequence of level names or None")
    normalized: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise TypeError("log levels must be strings")
        value = parse_level(item.strip()).value
        if value not in normalized:
            normalized.append(value)
    return normalized


def _validate_limit(limit: object) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError("limit must be an integer between 1 and 500")
    if limit < 1 or limit > 500:
        raise ValueError("limit must be an integer between 1 and 500")
    return limit


def _validate_cursor(cursor: object) -> int:
    if cursor is None:
        return 0
    if isinstance(cursor, bool) or not isinstance(cursor, int) or cursor < 0:
        raise ValueError("cursor must be a non-negative integer or None")
    return cursor


def _validate_max_scan_lines(max_scan_lines: object) -> int:
    if (
        isinstance(max_scan_lines, bool)
        or not isinstance(max_scan_lines, int)
        or max_scan_lines < 1
    ):
        raise ValueError("max_scan_lines must be a positive integer")
    return max_scan_lines


def _tail_lines(path: Path, max_lines: int) -> list[str]:
    with path.open("rb") as handle:
        handle.seek(0, 2)
        size = handle.tell()
        if size <= 0:
            return []
        position = size
        data = b""
        while (
            position > 0
            and data.count(b"\n") < max_lines + 1
            and len(data) < _TAIL_READ_MAX_BYTES
        ):
            read_size = min(_TAIL_READ_CHUNK_BYTES, position)
            position -= read_size
            handle.seek(position)
            data = handle.read(read_size) + data
    lines = data.decode("utf-8", errors="replace").splitlines()
    if position > 0 and lines:
        lines = lines[1:]
    if len(lines) > max_lines:
        lines = lines[-max_lines:]
    return lines


def _read_operational_jsonl(
    path: Path, max_scan_lines: int
) -> tuple[list[dict[str, Any]] | None, bool]:
    try:
        lines = _tail_lines(path, max_scan_lines)
    except (OSError, UnicodeError):
        return None, False
    events: list[dict[str, Any]] = []
    saw_console = False
    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except (json.JSONDecodeError, ValueError, RecursionError):
            saw_console = True
            continue
        if not isinstance(parsed, dict):
            saw_console = True
            continue
        events.append(
            {key: value for key, value in parsed.items() if isinstance(key, str)}
        )
    return events, saw_console


def _matches_operational_filters(
    event: Mapping[str, Any],
    *,
    components: Sequence[str],
    levels: Sequence[str],
    outcome: str | None,
    query: Mapping[str, str],
) -> bool:
    if components:
        component = event.get("component")
        if not isinstance(component, str) or component not in components:
            return False
    if levels:
        level = event.get("level")
        if not isinstance(level, str) or level.lower() not in levels:
            return False
    if outcome is not None and event.get("outcome") != outcome:
        return False
    return not (query and not _event_matches(event, query))


def query_operational_logs(
    *,
    operational_log_file: str | Path | None = None,
    ring_buffer: OperationalLogRingBuffer | None = None,
    components: Iterable[str] | str | None = None,
    levels: Iterable[str] | str | None = None,
    outcome: str | None = None,
    trace_id: str | None = None,
    job_id: str | None = None,
    request_id: str | None = None,
    tool_call_id: str | None = None,
    limit: int = 100,
    cursor: int | None = None,
    max_scan_lines: int = _DEFAULT_MAX_SCAN_LINES,
) -> OperationalLogQueryResult:
    """Query sanitized operational log events newest-first.

    The JSON Lines operational log file is preferred when it contains valid
    JSONL events; a console-formatted (non-JSONL) file or a missing file
    falls back to the bounded ring buffer. Content sinks are never read here:
    only the explicit ``operational_log_file`` and ``ring_buffer`` arguments
    are consulted. Every returned event is re-sanitized with the logging
    redaction layer and the result is strictly bounded by ``limit``.
    """

    checked_limit = _validate_limit(limit)
    checked_cursor = _validate_cursor(cursor)
    checked_scan_lines = _validate_max_scan_lines(max_scan_lines)
    normalized_components = _normalize_components(components)
    normalized_levels = _normalize_levels(levels)
    if outcome is not None:
        if not isinstance(outcome, str) or not outcome.strip():
            raise ValueError("outcome must be a non-empty string or None")
        outcome = outcome.strip()
    if operational_log_file is not None and not isinstance(
        operational_log_file, (str, Path)
    ):
        raise TypeError("operational_log_file must be a string, Path or None")
    if ring_buffer is not None and not isinstance(
        ring_buffer, OperationalLogRingBuffer
    ):
        raise TypeError("ring_buffer must be an OperationalLogRingBuffer or None")
    query = {
        key: value
        for key, value in {
            "trace_id": _require_optional_non_empty_str("trace_id", trace_id),
            "job_id": _require_optional_non_empty_str("job_id", job_id),
            "request_id": _require_optional_non_empty_str(
                "request_id", request_id
            ),
            "tool_call_id": _require_optional_non_empty_str(
                "tool_call_id", tool_call_id
            ),
        }.items()
        if value is not None
    }

    file_events: list[dict[str, Any]] | None = None
    saw_console = False
    if operational_log_file is not None:
        file_events, saw_console = _read_operational_jsonl(
            Path(operational_log_file), checked_scan_lines
        )

    source: OperationalLogSource
    raw_events: list[dict[str, Any]]
    if file_events is not None and not saw_console:
        source = "jsonl_file"
        raw_events = file_events
    elif ring_buffer is not None:
        source = "ring_buffer"
        raw_events = ring_buffer.snapshot()[-checked_scan_lines:]
    elif file_events is not None and file_events:
        source = "jsonl_file"
        raw_events = file_events
    else:
        return OperationalLogQueryResult(
            items=(),
            next_cursor=None,
            source="unavailable",
            unavailable=True,
            components=normalized_components,
            known_components=list(KNOWN_LOG_COMPONENTS),
        )

    matched = [
        event
        for event in raw_events
        if _matches_operational_filters(
            event,
            components=normalized_components,
            levels=normalized_levels,
            outcome=outcome,
            query=query,
        )
    ]
    matched.reverse()
    page = matched[checked_cursor : checked_cursor + checked_limit]
    next_cursor = (
        checked_cursor + checked_limit
        if checked_cursor + checked_limit < len(matched)
        else None
    )
    items = tuple(_sanitize_event(event) for event in page)
    return OperationalLogQueryResult(
        items=items,
        next_cursor=next_cursor,
        source=source,
        unavailable=False,
        components=normalized_components,
        known_components=list(KNOWN_LOG_COMPONENTS),
    )
