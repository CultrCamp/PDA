"""Auth and config audit integration with the logging bridge (LOG-31, spec §16-§17).

This module is the domain integration layer for authentication and configuration
audit records. It keeps existing auth/config policy rules and audit table schemas
unchanged while routing records through the explicit
:class:`~pda_logging.logging_audit.AuditCoordinator` (operational -> audit) and
:class:`~pda_logging.audit_bridge.LoggingAuditBridge` (committed audit ->
operational ``audit.<domain>.<action>`` event).

Contract
--------
* Auth and config audit records carry ``actor_scope``, ``action``,
  ``object_ref``, ``outcome``, trace IDs (``trace_id``/``request_id``), a
  policy/config version (``policy_version``) and an ``event_id``.
* Config change records carry only ``changed_fields`` (field names, never
  values), ``previous_version``, ``new_version`` and ``outcome``. Passwords,
  API keys, tokens, auth headers and any other secret value are never accepted
  or serialized into the audit record.
* Audit storage failure emits the safe ``audit.write_failed`` event and never
  raises into the caller. An already denied request stays denied: the failure
  never relaxes policy or re-executes side effects.
* Committed records bridge through :class:`LoggingAuditBridge` once with
  ``bridge_depth=1`` and ``source="logging_audit_bridge"``. Bridged events are
  ignored by the Layer 3 audit write guard
  (:func:`pda_logging.audit_bridge.should_ignore_for_audit_write`), so a
  bridged event never creates another audit row.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from pda_logging import emit
from pda_logging.audit_bridge import LoggingAuditBridge
from pda_logging.logging_audit import (
    AuditCoordinator,
    AuditRecord,
    AuditStoreProtocol,
    InMemoryReceiptStore,
    ReceiptStoreProtocol,
)

__all__ = [
    "AUTH_DOMAIN",
    "AUTH_POLICY_VERSION",
    "CONFIG_DOMAIN",
    "AuditBridgeResult",
    "AuthAuditBridge",
    "CallbackAuditStore",
    "ConfigAuditBridge",
    "InMemoryAuditStore",
    "auth_audit_record",
    "config_audit_record",
    "diff_config_field_names",
    "emit_audit_write_failed",
    "new_audit_event_id",
    "normalize_trace_id",
]

AUTH_DOMAIN = "auth"
CONFIG_DOMAIN = "config"
AUTH_POLICY_VERSION = "auth-policy-v1"

_AUDIT_COMPONENT = "audit"
_WRITE_FAILED_EVENT = "audit.write_failed"
_WRITE_FAILED_REASON = "audit_write_failed"


def _require_non_empty_str(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _require_optional_str(name: str, value: object) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{name} must be a string or None")
    return value


def new_audit_event_id(domain: str) -> str:
    """Return a fresh, unique audit event ID scoped to ``domain``."""

    _require_non_empty_str("domain", domain)
    return f"{domain}-{uuid4()}"


def normalize_trace_id(value: object) -> str | None:
    """Return a safe string trace/request ID, or ``None`` when absent.

    Missing IDs are never fabricated. UUID values from request state are
    stringified; non-string values are ignored.
    """

    if value is None:
        return None
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return None


def auth_audit_record(
    *,
    action: str,
    actor_scope: str,
    object_ref: str,
    outcome: str,
    trace_id: str | None = None,
    request_id: str | None = None,
    policy_version: str = AUTH_POLICY_VERSION,
    reason: str | None = None,
    metadata: Mapping[str, Any] | None = None,
    event_id: str | None = None,
) -> AuditRecord:
    """Build an auth-domain :class:`AuditRecord`.

    ``actor_scope`` identifies the actor scope (for example ``owner:<id>`` or
    ``anonymous``), ``object_ref`` the target resource, and ``trace_id`` /
    ``request_id`` only carry IDs that actually exist for the request.
    ``metadata`` must contain non-sensitive, structured values only.
    """

    return AuditRecord(
        event_id=event_id if event_id is not None else new_audit_event_id(AUTH_DOMAIN),
        domain=AUTH_DOMAIN,
        action=action,
        actor_scope=actor_scope,
        object_ref=object_ref,
        outcome=outcome,
        reason=reason,
        trace_id=_require_optional_str("trace_id", trace_id),
        request_id=_require_optional_str("request_id", request_id),
        policy_version=_require_non_empty_str("policy_version", policy_version),
        metadata=dict(metadata or {}),
    )


def config_audit_record(
    *,
    action: str,
    actor_scope: str,
    object_ref: str,
    outcome: str,
    changed_fields: Sequence[str],
    previous_version: str | None = None,
    new_version: str | None = None,
    trace_id: str | None = None,
    request_id: str | None = None,
    reason: str | None = None,
    event_id: str | None = None,
) -> AuditRecord:
    """Build a config-domain :class:`AuditRecord`.

    Only changed *field names* are recorded together with the previous/new
    configuration versions and the outcome. Secret values (passwords, API keys,
    tokens, auth headers) are never accepted as inputs and are never stored.
    """

    if isinstance(changed_fields, (str, bytes)) or not isinstance(
        changed_fields, Sequence
    ):
        raise TypeError("changed_fields must be a sequence of field names")
    field_names: list[str] = []
    for field_name in changed_fields:
        if not isinstance(field_name, str):
            raise TypeError("changed_fields entries must be strings")
        stripped = field_name.strip()
        if not stripped:
            raise ValueError("changed_fields entries must be non-empty strings")
        field_names.append(stripped)

    previous = _require_optional_str("previous_version", previous_version)
    new = _require_optional_str("new_version", new_version)
    metadata: dict[str, Any] = {
        "changed_fields": field_names,
        "previous_version": previous,
        "new_version": new,
    }
    return AuditRecord(
        event_id=(
            event_id if event_id is not None else new_audit_event_id(CONFIG_DOMAIN)
        ),
        domain=CONFIG_DOMAIN,
        action=action,
        actor_scope=actor_scope,
        object_ref=object_ref,
        outcome=outcome,
        reason=reason,
        trace_id=_require_optional_str("trace_id", trace_id),
        request_id=_require_optional_str("request_id", request_id),
        policy_version=new,
        metadata=metadata,
    )


def _collect_changed_fields(
    previous: object,
    current: object,
    path: str,
    changed: set[str],
) -> None:
    if isinstance(previous, Mapping) and isinstance(current, Mapping):
        keys = {key for key in previous if isinstance(key, str)}
        keys.update(key for key in current if isinstance(key, str))
        for key in sorted(keys):
            child = f"{path}.{key}" if path else key
            if key not in previous or key not in current:
                changed.add(child)
                continue
            _collect_changed_fields(previous[key], current[key], child, changed)
        return
    if isinstance(previous, (list, tuple)) and isinstance(current, (list, tuple)):
        if len(previous) != len(current):
            changed.add(path or "<root>")
        for index, (left, right) in enumerate(zip(previous, current, strict=False)):
            child = f"{path}[{index}]"
            _collect_changed_fields(left, right, child, changed)
        return
    if previous != current:
        changed.add(path or "<root>")


def diff_config_field_names(
    previous: Mapping[str, Any] | None,
    current: Mapping[str, Any] | None,
) -> list[str]:
    """Return sorted changed field names between two config mappings.

    Only field names (and list indices) are returned; values are compared but
    never included in the result. ``None`` is treated as an empty mapping so a
    first-time config write reports its top-level field names.
    """

    if previous is not None and not isinstance(previous, Mapping):
        raise TypeError("previous must be a mapping or None")
    if current is not None and not isinstance(current, Mapping):
        raise TypeError("current must be a mapping or None")
    changed: set[str] = set()
    _collect_changed_fields(
        previous if previous is not None else {},
        current if current is not None else {},
        "",
        changed,
    )
    return sorted(changed)


def emit_audit_write_failed(
    *,
    domain: str,
    action: str,
    denied: bool = False,
    stage: str | None = None,
) -> None:
    """Emit the safe ``audit.write_failed`` operational event.

    Only bounded domain/action metadata is included. Raw exception text, user
    content and secrets are never passed or serialized, and emission failures
    are swallowed so the caller's policy decision is preserved.
    """

    fields: dict[str, Any] = {"domain": domain, "action": action}
    if denied:
        fields["denied"] = True
    if stage is not None:
        fields["stage"] = stage
    try:
        emit(
            _AUDIT_COMPONENT,
            _WRITE_FAILED_EVENT,
            level="error",
            message="",
            outcome="failed",
            reason=_WRITE_FAILED_REASON,
            fields=fields,
        )
    except Exception:  # noqa: BLE001 - logging must never propagate
        return


@dataclass(frozen=True, slots=True)
class AuditBridgeResult:
    """Outcome of one coordinated audit write."""

    record: AuditRecord
    committed: bool


class CallbackAuditStore:
    """``AuditStoreProtocol`` adapter delegating writes to a callback.

    Used when an audit row must be appended to an existing transaction owned by
    the caller. The callback receives the coordinated :class:`AuditRecord` and
    returns the persisted record ID; any exception is treated as an audit
    storage failure by :class:`AuditCoordinator`.
    """

    def __init__(self, writer: Callable[[AuditRecord], str]) -> None:
        if not callable(writer):
            raise TypeError("writer must be callable")
        self._writer = writer

    def write_audit(
        self,
        record: AuditRecord,
        *,
        tx: Any = None,
        dedup_key: str | None = None,
    ) -> str:
        del tx, dedup_key
        return self._writer(record)


class InMemoryAuditStore:
    """Thread-safe in-memory ``AuditStoreProtocol`` for config audit commits.

    No existing append-only audit table covers configuration changes and audit
    table schema changes are out of scope, so the committed config record is
    bridged to the operational ``audit.config.<action>`` event. Production
    callers may inject a durable ``AuditStoreProtocol`` implementation instead.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: list[AuditRecord] = []
        self._ids_by_dedup_key: dict[str, str] = {}

    @property
    def records(self) -> tuple[AuditRecord, ...]:
        """Snapshot of committed records in insertion order."""

        with self._lock:
            return tuple(self._records)

    def write_audit(
        self,
        record: AuditRecord,
        *,
        tx: Any = None,
        dedup_key: str | None = None,
    ) -> str:
        if not isinstance(record, AuditRecord):
            raise TypeError("record must be an AuditRecord")
        del tx
        with self._lock:
            if dedup_key is not None and dedup_key in self._ids_by_dedup_key:
                return self._ids_by_dedup_key[dedup_key]
            self._records.append(record)
            record_id = record.event_id
            if dedup_key is not None:
                self._ids_by_dedup_key[dedup_key] = record_id
            return record_id


class _NoopTransaction:
    """Minimal ``TransactionProtocol`` for an outer transaction owner."""

    def __init__(self) -> None:
        self.committed = False
        self.rolled_back = False

    def commit(self) -> None:
        self.committed = True

    def rollback(self) -> None:
        self.rolled_back = True


def _noop_state_change(tx: _NoopTransaction) -> None:
    del tx


class AuthAuditBridge:
    """Coordinate auth audit writes and bridge committed records.

    ``record_in_transaction`` writes the auth audit row through an
    :class:`AuditCoordinator` bound to the caller's transaction, so a failed
    write emits ``audit.write_failed`` and rolls back the coordinator without
    relaxing the caller's denial or re-running effects. The caller emits the
    returned record only after the owning transaction commits.
    """

    def __init__(self, *, logging_bridge: LoggingAuditBridge | None = None) -> None:
        self._logging_bridge = (
            logging_bridge if logging_bridge is not None else LoggingAuditBridge()
        )

    @property
    def logging_bridge(self) -> LoggingAuditBridge:
        return self._logging_bridge

    def record_in_transaction(
        self,
        audit_record: AuditRecord,
        *,
        write: Callable[[AuditRecord], str],
        denied: bool = False,
    ) -> AuditBridgeResult:
        if not isinstance(audit_record, AuditRecord):
            raise TypeError("audit_record must be an AuditRecord")
        if audit_record.domain != AUTH_DOMAIN:
            raise ValueError("auth bridge requires an auth-domain AuditRecord")
        if not callable(write):
            raise TypeError("write must be callable")
        coordinator = AuditCoordinator(CallbackAuditStore(write))
        committed = coordinator.execute_in_transaction(
            _NoopTransaction,
            _noop_state_change,
            audit_record,
            denied=denied,
        )
        return AuditBridgeResult(record=audit_record, committed=committed)

    def emit_committed(
        self,
        record: AuditRecord,
        *,
        audit_record_id: str | None = None,
    ) -> bool:
        """Bridge one committed auth record to ``audit.auth.<action>``."""

        if not isinstance(record, AuditRecord):
            raise TypeError("record must be an AuditRecord")
        return self._logging_bridge.emit_committed_audit(
            record,
            audit_record_id=audit_record_id,
        )


class ConfigAuditBridge:
    """Record config change audits through the coordinator and bridge them.

    ``record_change`` commits the non-sensitive config :class:`AuditRecord`
    through :meth:`AuditCoordinator.record_cross_store` and, only when that
    commit succeeds, emits ``audit.config.<action>`` once via
    :class:`LoggingAuditBridge`. On audit storage failure the coordinator emits
    the safe ``audit.write_failed`` event and the config side effect is never
    re-executed.
    """

    def __init__(
        self,
        audit_store: AuditStoreProtocol | None = None,
        *,
        receipt_store: ReceiptStoreProtocol | None = None,
        logging_bridge: LoggingAuditBridge | None = None,
    ) -> None:
        self._audit_store: AuditStoreProtocol = (
            audit_store if audit_store is not None else InMemoryAuditStore()
        )
        self._receipt_store: ReceiptStoreProtocol = (
            receipt_store if receipt_store is not None else InMemoryReceiptStore()
        )
        self._logging_bridge = (
            logging_bridge if logging_bridge is not None else LoggingAuditBridge()
        )
        self._coordinator = AuditCoordinator(self._audit_store, self._receipt_store)

    @property
    def logging_bridge(self) -> LoggingAuditBridge:
        return self._logging_bridge

    @property
    def audit_store(self) -> AuditStoreProtocol:
        return self._audit_store

    @property
    def write_failure_count(self) -> int:
        return self._coordinator.write_failure_count

    def record_change(
        self,
        *,
        action: str,
        actor_scope: str,
        object_ref: str,
        changed_fields: Sequence[str],
        previous_version: str | None,
        new_version: str | None,
        outcome: str,
        trace_id: str | None = None,
        request_id: str | None = None,
        reason: str | None = None,
        event_id: str | None = None,
    ) -> AuditBridgeResult:
        record = config_audit_record(
            action=action,
            actor_scope=actor_scope,
            object_ref=object_ref,
            outcome=outcome,
            changed_fields=changed_fields,
            previous_version=previous_version,
            new_version=new_version,
            trace_id=trace_id,
            request_id=request_id,
            reason=reason,
            event_id=event_id,
        )
        committed = self._coordinator.record_cross_store(
            record,
            dedup_key=record.event_id,
        )
        if committed:
            self._logging_bridge.emit_committed_audit(record)
        return AuditBridgeResult(record=record, committed=committed)
