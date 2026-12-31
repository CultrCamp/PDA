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
import threading
from collections import deque
from collections.abc import Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pda_logging.logging_audit import AuditRecord
from pda_logging.redaction import sanitize_control_chars, sanitize_fields
from pda_logging.schema import EventEnvelope

__all__ = [
    "AUDIT_TABLES",
    "AuditReaderProtocol",
    "LoggingAuditView",
    "LoggingAuditViewResult",
    "OperationalLogRingBuffer",
]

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
