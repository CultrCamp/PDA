"""Audit-to-operational logging bridge (LOG-16).

This module is standard-library only and imports only from ``pda_logging``.
It converts committed :class:`~pda_logging.logging_audit.AuditRecord` rows
into operational events named ``audit.<domain>.<action>`` without ever
creating audit rows from log calls.

The bridge applies a three-layer loop guard so audit-to-operational and
operational-to-audit hooks cannot feed each other:

1. **Origin check** — any record or event carrying ``bridge_depth >= 1``,
   ``source == "logging_audit_bridge"`` or ``audit_bridge=True`` is refused
   before conversion.
2. **``ContextVar`` depth counter** — the depth is incremented while the
   bridge emits and sinks write; any re-entrant bridge or logging/audit hook
   call is refused while the depth is greater than zero.
3. **Audit write-path guard** — :func:`should_ignore_for_audit_write` (and
   :func:`guard_audit_write`) reports bridged events, including events whose
   dedup key matches a bridge-emitted key, so an operational-to-audit hook
   never converts a bridged event back into an audit row.

Each committed audit record is emitted at most once. Deduplication is keyed
on the original audit record ID (or the record's ``event_id`` when no ID is
supplied), both in the bridge's bounded thread-safe set and as the runtime
``emit_once`` dedup key. Sink or emit failures never raise into the caller
and are counted in :attr:`LoggingAuditBridge.failure_count`.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Collection, Mapping
from contextvars import ContextVar
from typing import Any

import pda_logging.runtime as _runtime
from pda_logging.logging_audit import AuditRecord
from pda_logging.redaction import sanitize_fields
from pda_logging.schema import EventEnvelope

__all__ = [
    "AUDIT_BRIDGE_SOURCE",
    "LoggingAuditBridge",
    "current_bridge_depth",
    "guard_audit_write",
    "is_bridge_originated_event",
    "is_bridge_reentrant",
    "should_ignore_for_audit_write",
]

AUDIT_BRIDGE_SOURCE = "logging_audit_bridge"

_BRIDGE_DEPTH: ContextVar[int] = ContextVar(
    "pda_audit_bridge_depth",
    default=0,
)

_BRIDGE_COMPONENT = "audit"
_TRACE_ID_FIELDS: tuple[str, ...] = (
    "trace_id",
    "job_id",
    "request_id",
    "tool_call_id",
)
_DEDUP_KEY_FIELDS: tuple[str, ...] = (
    "dedup_key",
    "audit_record_id",
    "bridge_dedup_key",
)

# Allow-listed, names-only metadata that may be forwarded from a committed
# audit record onto the bridged operational event. Values are strictly
# validated: ``changed_fields`` holds bounded field-name tokens only (never
# values) and ``previous_version`` is a bounded version token. Anything else
# in ``record.metadata`` is intentionally ignored so secrets, raw user text and
# arbitrary metadata can never cross the bridge.
_MAX_CHANGED_FIELDS = 64
_MAX_FIELD_NAME_LENGTH = 128
_MAX_VERSION_LENGTH = 64
_SAFE_FIELD_NAME_RE = re.compile(r"^[A-Za-z0-9_.<>\[\]-]{1,128}$")
_SAFE_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

_GLOBAL_DEDUP_LOCK = threading.Lock()
_GLOBAL_DEDUP_KEYS: OrderedDict[str, None] = OrderedDict()
_GLOBAL_DEDUP_MAX_SIZE = 10_000


def current_bridge_depth() -> int:
    """Return the current audit bridge re-entrancy depth."""

    return int(_BRIDGE_DEPTH.get())


def is_bridge_reentrant() -> bool:
    """Return whether the current context is inside a bridge emission."""

    return current_bridge_depth() > 0


def _marker_true(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value >= 1
    if isinstance(value, str):
        return value.strip().lower() in {"true", "1", "yes"}
    return False


def _depth_value(value: object) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return 0
    return 0


def _field_candidates(source: object) -> list[Mapping[str, Any]]:
    candidates: list[Mapping[str, Any]] = []
    if isinstance(source, EventEnvelope):
        candidates.append(source.fields)
        return candidates
    if isinstance(source, AuditRecord):
        candidates.append(source.metadata)
        return candidates
    if isinstance(source, Mapping):
        candidates.append(source)
        nested = source.get("fields")
        if isinstance(nested, Mapping) and nested is not source:
            candidates.append(nested)
        return candidates
    fields_attr = getattr(source, "fields", None)
    if isinstance(fields_attr, Mapping):
        candidates.append(fields_attr)
    metadata_attr = getattr(source, "metadata", None)
    if isinstance(metadata_attr, Mapping):
        candidates.append(metadata_attr)
    return candidates


def _has_bridge_marker(candidates: Collection[Mapping[str, Any]]) -> bool:
    for mapping in candidates:
        if _depth_value(mapping.get("bridge_depth")) >= 1:
            return True
        if mapping.get("source") == AUDIT_BRIDGE_SOURCE:
            return True
        if _marker_true(mapping.get("audit_bridge")):
            return True
    return False


def _extract_dedup_keys(
    candidates: Collection[Mapping[str, Any]],
) -> tuple[str, ...]:
    keys: list[str] = []
    for mapping in candidates:
        for name in _DEDUP_KEY_FIELDS:
            value = mapping.get(name)
            if isinstance(value, str) and value.strip():
                keys.append(value)
    return tuple(keys)


def _known_bridge_dedup_keys() -> frozenset[str]:
    with _GLOBAL_DEDUP_LOCK:
        return frozenset(_GLOBAL_DEDUP_KEYS)


def _remember_bridge_dedup_key(dedup_key: str) -> None:
    with _GLOBAL_DEDUP_LOCK:
        _GLOBAL_DEDUP_KEYS[dedup_key] = None
        while len(_GLOBAL_DEDUP_KEYS) > _GLOBAL_DEDUP_MAX_SIZE:
            _GLOBAL_DEDUP_KEYS.popitem(last=False)


def is_bridge_originated_event(
    fields_or_envelope: object,
    *,
    bridge_dedup_keys: Collection[str] | None = None,
) -> bool:
    """Return whether an event, envelope or record is bridge-originated.

    A value is bridge-originated when its fields/metadata carry
    ``bridge_depth >= 1``, ``source == AUDIT_BRIDGE_SOURCE`` or
    ``audit_bridge=True``, or when its dedup key matches a bridge-emitted
    dedup key. Missing markers and unrelated events return ``False``.
    """

    candidates = _field_candidates(fields_or_envelope)
    if _has_bridge_marker(candidates):
        return True
    keys = _extract_dedup_keys(candidates)
    if not keys:
        return False
    known = set(_known_bridge_dedup_keys())
    if bridge_dedup_keys is not None:
        known.update(
            key for key in bridge_dedup_keys if isinstance(key, str)
        )
    return any(key in known for key in keys)


def should_ignore_for_audit_write(
    event_or_fields: object,
    *,
    bridge_dedup_keys: Collection[str] | None = None,
) -> bool:
    """Return whether an operational event must not become an audit row.

    This is the Layer 3 audit write-path guard. It returns ``True`` for
    bridge-originated events and for events whose dedup key matches a
    bridge-emitted dedup key. It also returns ``True`` while the current
    context is inside a bridge emission (Layer 2 re-entrancy guard).
    """

    if is_bridge_reentrant():
        return True
    return is_bridge_originated_event(
        event_or_fields,
        bridge_dedup_keys=bridge_dedup_keys,
    )


def guard_audit_write(
    event_or_fields: object,
    *,
    bridge_dedup_keys: Collection[str] | None = None,
) -> bool:
    """Alias of :func:`should_ignore_for_audit_write`.

    Returns ``True`` when the audit write path must ignore the event.
    """

    return should_ignore_for_audit_write(
        event_or_fields,
        bridge_dedup_keys=bridge_dedup_keys,
    )


def _require_non_empty_str(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _safe_changed_fields(value: object) -> list[str] | None:
    """Return bounded safe field-name tokens or ``None`` when not forwardable."""

    if isinstance(value, (str, bytes)) or not isinstance(value, (list, tuple)):
        return None
    names: list[str] = []
    for item in value:
        if len(names) >= _MAX_CHANGED_FIELDS:
            break
        if not isinstance(item, str):
            continue
        stripped = item.strip()
        if not stripped or len(stripped) > _MAX_FIELD_NAME_LENGTH:
            continue
        if not _SAFE_FIELD_NAME_RE.fullmatch(stripped):
            continue
        names.append(stripped)
    if not names and value:
        return None
    return names


def _safe_version(value: object) -> str | None:
    """Return a bounded safe version token or ``None`` when not forwardable."""

    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped or len(stripped) > _MAX_VERSION_LENGTH:
        return None
    if not _SAFE_VERSION_RE.fullmatch(stripped):
        return None
    return stripped


class LoggingAuditBridge:
    """Bridge committed audit records into operational log events.

    ``emit_committed_audit`` emits ``audit.<domain>.<action>`` once per
    original audit record ID. The bridge is thread-safe and bounded: its
    in-memory dedup set keeps at most ``max_dedup_keys`` entries (oldest
    evicted first). ``emitter`` defaults to :func:`pda_logging.emit_once` and
    may be injected for tests; it receives the same keyword arguments as
    ``emit_once`` and returns a boolean success value.
    """

    def __init__(
        self,
        *,
        emitter: Callable[..., bool] | None = None,
        max_dedup_keys: int = 10_000,
    ) -> None:
        if emitter is not None and not callable(emitter):
            raise TypeError("emitter must be callable or None")
        if (
            isinstance(max_dedup_keys, bool)
            or not isinstance(max_dedup_keys, int)
            or max_dedup_keys < 1
        ):
            raise ValueError("max_dedup_keys must be a positive integer")
        self._emitter = emitter
        self._max_dedup_keys = max_dedup_keys
        self._lock = threading.Lock()
        self._in_flight: set[str] = set()
        self._emitted_keys: OrderedDict[str, None] = OrderedDict()
        self._loop_blocked_count = 0
        self._failure_count = 0
        self._emitted_count = 0

    @property
    def loop_blocked_count(self) -> int:
        """Number of loop-guard refusals observed by this bridge."""

        with self._lock:
            return self._loop_blocked_count

    @property
    def failure_count(self) -> int:
        """Number of emit/sink failures observed by this bridge."""

        with self._lock:
            return self._failure_count

    @property
    def emitted_count(self) -> int:
        """Number of audit records emitted successfully."""

        with self._lock:
            return self._emitted_count

    @property
    def bridge_dedup_keys(self) -> frozenset[str]:
        """Snapshot of dedup keys already emitted by this bridge."""

        with self._lock:
            return frozenset(self._emitted_keys)

    def _record_loop_blocked(self) -> None:
        with self._lock:
            self._loop_blocked_count += 1

    def _record_failure(self) -> None:
        with self._lock:
            self._failure_count += 1

    def _claim(self, dedup_key: str) -> bool:
        with self._lock:
            if dedup_key in self._emitted_keys or dedup_key in self._in_flight:
                return False
            self._in_flight.add(dedup_key)
            return True

    def _release(self, dedup_key: str) -> None:
        with self._lock:
            self._in_flight.discard(dedup_key)

    def _finalize_success(self, dedup_key: str) -> None:
        with self._lock:
            self._in_flight.discard(dedup_key)
            self._emitted_keys[dedup_key] = None
            while len(self._emitted_keys) > self._max_dedup_keys:
                self._emitted_keys.popitem(last=False)
            self._emitted_count += 1
        _remember_bridge_dedup_key(dedup_key)

    def _emit(self, **kwargs: Any) -> bool:
        emitter = (
            self._emitter if self._emitter is not None else _runtime.emit_once
        )
        return bool(emitter(**kwargs))

    def should_ignore_for_audit_write(
        self,
        event_or_fields: object,
        *,
        bridge_dedup_keys: Collection[str] | None = None,
    ) -> bool:
        """Bridge-aware alias of :func:`should_ignore_for_audit_write`."""

        keys = set(self.bridge_dedup_keys)
        if bridge_dedup_keys is not None:
            keys.update(
                key for key in bridge_dedup_keys if isinstance(key, str)
            )
        return should_ignore_for_audit_write(
            event_or_fields,
            bridge_dedup_keys=keys,
        )

    def guard_audit_write(
        self,
        event_or_fields: object,
        *,
        bridge_dedup_keys: Collection[str] | None = None,
    ) -> bool:
        """Bridge-aware alias of :func:`guard_audit_write`."""

        return self.should_ignore_for_audit_write(
            event_or_fields,
            bridge_dedup_keys=bridge_dedup_keys,
        )

    def emit_committed_audit(
        self,
        record: AuditRecord,
        *,
        audit_record_id: str | None = None,
    ) -> bool:
        """Emit one operational event for a committed audit record.

        The event name is ``audit.<domain>.<action>`` and its fields carry
        ``bridge_depth=1``, ``source=AUDIT_BRIDGE_SOURCE``,
        ``audit_bridge=True``, the original audit record ID, actor scope,
        object reference and policy version. Only non-``None`` trace IDs from
        the record are attached; missing IDs are never fabricated.

        Returns ``True`` when the event was emitted. Returns ``False`` when
        the call is refused by the loop guard, the record was already emitted
        (replay) or emission failed. Failures never raise into the caller and
        are counted in :attr:`failure_count`.
        """

        if not isinstance(record, AuditRecord):
            raise TypeError("record must be an AuditRecord")
        if audit_record_id is not None:
            _require_non_empty_str("audit_record_id", audit_record_id)

        if is_bridge_reentrant():
            self._record_loop_blocked()
            return False
        if is_bridge_originated_event(record):
            self._record_loop_blocked()
            return False

        dedup_key = (
            audit_record_id
            if audit_record_id is not None
            else record.event_id
        )
        _require_non_empty_str("dedup_key", dedup_key)
        if not self._claim(dedup_key):
            return False

        fields_payload: dict[str, Any] = {
            "bridge_depth": 1,
            "source": AUDIT_BRIDGE_SOURCE,
            "audit_bridge": True,
            "audit_record_id": dedup_key,
            "actor_scope": record.actor_scope,
            "object_ref": record.object_ref,
            "policy_version": record.policy_version,
        }
        changed_fields = _safe_changed_fields(record.metadata.get("changed_fields"))
        if changed_fields is not None:
            fields_payload["changed_fields"] = changed_fields
        previous_version = _safe_version(record.metadata.get("previous_version"))
        if previous_version is not None:
            fields_payload["previous_version"] = previous_version
        fields = sanitize_fields(fields_payload)
        trace: dict[str, Any] = {}
        for name in _TRACE_ID_FIELDS:
            value = getattr(record, name)
            if value is not None:
                trace[name] = value
        event_name = f"audit.{record.domain}.{record.action}"

        depth = current_bridge_depth()
        token = _BRIDGE_DEPTH.set(depth + 1)
        try:
            emitted = self._emit(
                component=_BRIDGE_COMPONENT,
                event=event_name,
                dedup_key=dedup_key,
                level="info",
                message="",
                outcome=record.outcome,
                fields=fields,
                trace=trace,
            )
        except Exception:  # noqa: BLE001 - bridge failure must not propagate
            self._record_failure()
            self._release(dedup_key)
            return False
        finally:
            _BRIDGE_DEPTH.reset(token)

        if not emitted:
            self._record_failure()
            self._release(dedup_key)
            return False

        self._finalize_success(dedup_key)
        return True
