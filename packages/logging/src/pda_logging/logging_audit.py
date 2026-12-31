"""Operational-to-audit bridge coordinator (LOG-15).

This module is standard-library only and imports only from ``pda_logging``.
It provides the explicit boundary between domain state changes and the
append-only audit store:

* :class:`AuditCoordinator` commits a domain state change and its audit
  record in one transaction when they share a store, or persists a
  non-sensitive :class:`AuditReceipt` when the stores cannot commit
  atomically.
* Replaying receipts never re-runs domain state changes, external effects or
  slot releases. Deduplication is keyed by ``dedup_key`` and is enforced both
  in the receipt store and by passing ``dedup_key`` to the audit store so
  retries and process restarts cannot create duplicate audit rows.
* Logging calls never create audit rows. Only explicit
  :class:`AuditCoordinator` methods call ``AuditStoreProtocol.write_audit``.
* Audit write failures are observed through the safe
  ``audit.write_failed`` operational event and a thread-safe failure
  counter. Raw exception text, user/model content and secrets are never
  included.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, TypeVar, runtime_checkable

import pda_logging.runtime as _runtime
from pda_logging.redaction import sanitize_fields
from pda_logging.schema import format_utc_timestamp, validate_utc_timestamp

__all__ = [
    "AUDIT_DOMAINS",
    "AuditCoordinator",
    "AuditReceipt",
    "AuditReconcileSummary",
    "AuditRecord",
    "AuditStoreProtocol",
    "InMemoryReceiptStore",
    "JsonlFileReceiptStore",
    "ReceiptStoreProtocol",
    "TransactionProtocol",
]

AUDIT_DOMAINS: frozenset[str] = frozenset(
    {
        "auth",
        "provider",
        "tool",
        "notification",
        "config",
        "character",
    }
)

_WRITE_FAILED_EVENT = "audit.write_failed"
_WRITE_FAILED_REASON = "audit_write_failed"
_AUDIT_COMPONENT = "audit"


def _require_non_empty_str(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _require_optional_str(name: str, value: object) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{name} must be a string or None")
    return value


def _require_bool(name: str, value: object) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{name} must be a boolean")
    return value


def _require_non_negative_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


@dataclass(frozen=True, slots=True)
class AuditRecord:
    """One append-only audit record.

    ``metadata`` is sanitized with the logging redaction layer so forbidden
    keys and sensitive patterns do not cross the audit boundary. Callers must
    still pass only non-sensitive, structured metadata; redaction is a safety
    net, not an authorization to include raw user or model text.
    """

    event_id: str
    domain: str
    action: str
    actor_scope: str
    object_ref: str
    outcome: str
    reason: str | None = None
    trace_id: str | None = None
    job_id: str | None = None
    request_id: str | None = None
    tool_call_id: str | None = None
    policy_version: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _require_non_empty_str("event_id", self.event_id)
        _require_non_empty_str("domain", self.domain)
        if self.domain not in AUDIT_DOMAINS:
            raise ValueError(f"unsupported audit domain: {self.domain!r}")
        _require_non_empty_str("action", self.action)
        _require_non_empty_str("actor_scope", self.actor_scope)
        _require_non_empty_str("object_ref", self.object_ref)
        _require_non_empty_str("outcome", self.outcome)
        _require_optional_str("reason", self.reason)
        _require_optional_str("trace_id", self.trace_id)
        _require_optional_str("job_id", self.job_id)
        _require_optional_str("request_id", self.request_id)
        _require_optional_str("tool_call_id", self.tool_call_id)
        _require_optional_str("policy_version", self.policy_version)

        if not isinstance(self.metadata, Mapping):
            raise TypeError("metadata must be a mapping with string keys")
        for key in self.metadata:
            if not isinstance(key, str):
                raise TypeError("metadata keys must be strings")
        object.__setattr__(
            self,
            "metadata",
            sanitize_fields(self.metadata),
        )


def _audit_record_to_mapping(record: AuditRecord) -> dict[str, Any]:
    return {
        "event_id": record.event_id,
        "domain": record.domain,
        "action": record.action,
        "actor_scope": record.actor_scope,
        "object_ref": record.object_ref,
        "outcome": record.outcome,
        "reason": record.reason,
        "trace_id": record.trace_id,
        "job_id": record.job_id,
        "request_id": record.request_id,
        "tool_call_id": record.tool_call_id,
        "policy_version": record.policy_version,
        "metadata": dict(record.metadata),
    }


def _mapping_optional_str(data: Mapping[str, Any], name: str) -> str | None:
    value = data.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"receipt record field {name!r} must be a string")
    return value


def _audit_record_from_mapping(data: object) -> AuditRecord:
    if not isinstance(data, Mapping):
        raise TypeError("receipt record must be a JSON object")
    for name in (
        "event_id",
        "domain",
        "action",
        "actor_scope",
        "object_ref",
        "outcome",
    ):
        if not isinstance(data.get(name), str):
            raise TypeError(f"receipt record field {name!r} must be a string")
    raw_metadata = data.get("metadata", {})
    if not isinstance(raw_metadata, Mapping):
        raise TypeError("receipt record metadata must be a JSON object")
    metadata: dict[str, Any] = {}
    for key, value in raw_metadata.items():
        if not isinstance(key, str):
            raise TypeError("receipt record metadata keys must be strings")
        metadata[key] = value
    return AuditRecord(
        event_id=data["event_id"],
        domain=data["domain"],
        action=data["action"],
        actor_scope=data["actor_scope"],
        object_ref=data["object_ref"],
        outcome=data["outcome"],
        reason=_mapping_optional_str(data, "reason"),
        trace_id=_mapping_optional_str(data, "trace_id"),
        job_id=_mapping_optional_str(data, "job_id"),
        request_id=_mapping_optional_str(data, "request_id"),
        tool_call_id=_mapping_optional_str(data, "tool_call_id"),
        policy_version=_mapping_optional_str(data, "policy_version"),
        metadata=metadata,
    )


@runtime_checkable
class AuditStoreProtocol(Protocol):
    """Append-only audit persistence contract.

    ``tx`` is an optional same-store transaction handle. When provided, the
    audit write must participate in that transaction.

    ``dedup_key`` identifies a logical audit record across retries and
    process restarts. Stores should treat a repeated ``dedup_key`` as the
    same record and return the existing record ID without appending a
    duplicate row.
    """

    def write_audit(
        self,
        record: AuditRecord,
        *,
        tx: Any = None,
        dedup_key: str | None = None,
    ) -> str:
        """Persist ``record`` and return the persisted audit record ID."""


@dataclass(frozen=True, slots=True)
class AuditReceipt:
    """Durable, non-sensitive cross-store audit receipt.

    A receipt carries only the audit record and its deduplication key. It
    never contains raw user/model text, secrets or exception messages.
    """

    dedup_key: str
    record: AuditRecord
    created_at: str
    attempts: int = 0

    def __post_init__(self) -> None:
        _require_non_empty_str("dedup_key", self.dedup_key)
        if not isinstance(self.record, AuditRecord):
            raise TypeError("record must be an AuditRecord")
        validate_utc_timestamp(self.created_at)
        _require_non_negative_int("attempts", self.attempts)


def _receipt_to_entry(receipt: AuditReceipt) -> dict[str, Any]:
    return {
        "type": "receipt",
        "dedup_key": receipt.dedup_key,
        "record": _audit_record_to_mapping(receipt.record),
        "created_at": receipt.created_at,
        "attempts": receipt.attempts,
    }


def _receipt_from_entry(entry: Mapping[str, Any]) -> AuditReceipt:
    dedup_key = entry.get("dedup_key")
    created_at = entry.get("created_at")
    attempts = entry.get("attempts", 0)
    if not isinstance(dedup_key, str):
        raise TypeError("receipt dedup_key must be a string")
    if not dedup_key.strip():
        raise ValueError("receipt dedup_key must be a non-empty string")
    if not isinstance(created_at, str):
        raise TypeError("receipt created_at must be a string")
    if isinstance(attempts, bool) or not isinstance(attempts, int):
        raise TypeError("receipt attempts must be an integer")
    if attempts < 0:
        raise ValueError("receipt attempts must be a non-negative integer")
    return AuditReceipt(
        dedup_key=dedup_key,
        record=_audit_record_from_mapping(entry.get("record")),
        created_at=created_at,
        attempts=attempts,
    )


@runtime_checkable
class ReceiptStoreProtocol(Protocol):
    """Durable receipt store contract for cross-store reconciliation.

    Production cross-store callers must inject a durable implementation so a
    fresh coordinator after restart can see pending receipts and reconciled
    dedup keys. The built-in :class:`InMemoryReceiptStore` is for tests and
    in-memory fallback only.
    """

    def save_receipt(self, receipt: AuditReceipt) -> bool:
        """Idempotently save ``receipt`` by ``dedup_key``.

        Returns ``True`` when the receipt was newly saved and ``False`` when
        a receipt with the same ``dedup_key`` already exists or was already
        reconciled.
        """

    def list_pending(self) -> Sequence[AuditReceipt]:
        """Return receipts that have not been reconciled yet."""

    def mark_reconciled(self, dedup_key: str) -> None:
        """Mark ``dedup_key`` as reconciled so it is not replayed again."""

    def is_reconciled(self, dedup_key: str) -> bool:
        """Return whether ``dedup_key`` was already reconciled."""


@runtime_checkable
class TransactionProtocol(Protocol):
    """Minimal same-store transaction handle."""

    def commit(self) -> None:
        """Commit the transaction."""

    def rollback(self) -> None:
        """Roll back the transaction."""


_TransactionT = TypeVar("_TransactionT", bound=TransactionProtocol)


class InMemoryReceiptStore:
    """Thread-safe in-memory receipt store for tests and fallback use.

    State is lost on process restart. Production cross-store callers must
    inject a durable store such as :class:`JsonlFileReceiptStore` instead.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._receipts: dict[str, AuditReceipt] = {}
        self._reconciled: set[str] = set()

    def save_receipt(self, receipt: AuditReceipt) -> bool:
        if not isinstance(receipt, AuditReceipt):
            raise TypeError("receipt must be an AuditReceipt")
        with self._lock:
            if (
                receipt.dedup_key in self._reconciled
                or receipt.dedup_key in self._receipts
            ):
                return False
            self._receipts[receipt.dedup_key] = receipt
            return True

    def list_pending(self) -> Sequence[AuditReceipt]:
        with self._lock:
            return tuple(
                receipt
                for dedup_key, receipt in self._receipts.items()
                if dedup_key not in self._reconciled
            )

    def mark_reconciled(self, dedup_key: str) -> None:
        _require_non_empty_str("dedup_key", dedup_key)
        with self._lock:
            self._reconciled.add(dedup_key)

    def is_reconciled(self, dedup_key: str) -> bool:
        _require_non_empty_str("dedup_key", dedup_key)
        with self._lock:
            return dedup_key in self._reconciled


class JsonlFileReceiptStore:
    """Durable JSON-lines receipt store for cross-store reconciliation.

    Each line records either a saved :class:`AuditReceipt` or a reconciled
    dedup key. The file is loaded on startup and every mutation is appended
    with ``flush`` + ``fsync`` so a fresh coordinator after restart observes
    pending receipts and already reconciled keys. Thread-safe within one
    process; callers must serialize cross-process writers.
    """

    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._lock = threading.Lock()
        self._receipts: dict[str, AuditReceipt] = {}
        self._reconciled: set[str] = set()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._load()

    @property
    def path(self) -> Path:
        return self._path

    def _load(self) -> None:
        if not self._path.exists():
            return
        with self._path.open("r", encoding="utf-8") as handle:
            for line_number, raw_line in enumerate(handle, start=1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        f"corrupt receipt store entry at line {line_number}"
                    ) from exc
                if not isinstance(entry, Mapping):
                    raise TypeError(
                        f"corrupt receipt store entry at line {line_number}"
                    )
                entry_type = entry.get("type")
                if entry_type == "receipt":
                    try:
                        receipt = _receipt_from_entry(entry)
                    except (TypeError, ValueError) as exc:
                        raise ValueError(
                            f"corrupt receipt store entry at line "
                            f"{line_number}"
                        ) from exc
                    self._receipts[receipt.dedup_key] = receipt
                elif entry_type == "reconciled":
                    dedup_key = entry.get("dedup_key")
                    if not isinstance(dedup_key, str):
                        raise TypeError(
                            f"corrupt receipt store entry at line "
                            f"{line_number}"
                        )
                    if not dedup_key.strip():
                        raise ValueError(
                            f"corrupt receipt store entry at line "
                            f"{line_number}"
                        )
                    self._reconciled.add(dedup_key)
                else:
                    raise ValueError(
                        f"unsupported receipt store entry at line "
                        f"{line_number}"
                    )

    def _append_entry(self, entry: Mapping[str, Any]) -> None:
        line = json.dumps(entry, ensure_ascii=False, sort_keys=True)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def save_receipt(self, receipt: AuditReceipt) -> bool:
        if not isinstance(receipt, AuditReceipt):
            raise TypeError("receipt must be an AuditReceipt")
        with self._lock:
            if (
                receipt.dedup_key in self._reconciled
                or receipt.dedup_key in self._receipts
            ):
                return False
            self._append_entry(_receipt_to_entry(receipt))
            self._receipts[receipt.dedup_key] = receipt
            return True

    def list_pending(self) -> Sequence[AuditReceipt]:
        with self._lock:
            return tuple(
                receipt
                for dedup_key, receipt in self._receipts.items()
                if dedup_key not in self._reconciled
            )

    def mark_reconciled(self, dedup_key: str) -> None:
        _require_non_empty_str("dedup_key", dedup_key)
        with self._lock:
            if dedup_key in self._reconciled:
                return
            self._append_entry({"type": "reconciled", "dedup_key": dedup_key})
            self._reconciled.add(dedup_key)

    def is_reconciled(self, dedup_key: str) -> bool:
        _require_non_empty_str("dedup_key", dedup_key)
        with self._lock:
            return dedup_key in self._reconciled


@dataclass(frozen=True, slots=True)
class AuditReconcileSummary:
    """Result of one :meth:`AuditCoordinator.reconcile_receipts` pass.

    ``reconciled`` counts receipts whose audit row was written and whose
    receipt was marked reconciled. ``failed`` counts receipts (or the whole
    pass, for a ``list_pending`` failure) where a step raised. ``skipped``
    counts receipts that were already reconciled and were marked as such.
    """

    reconciled: int = 0
    failed: int = 0
    skipped: int = 0


class AuditCoordinator:
    """Explicit operational-to-audit coordinator.

    ``execute_in_transaction`` commits a same-store state change and audit
    record together. ``record_cross_store`` handles non-atomic boundaries by
    saving a non-sensitive receipt on audit failure. ``reconcile_receipts``
    replays pending receipts idempotently without re-running domain effects.

    Production cross-store callers MUST inject a durable
    :class:`ReceiptStoreProtocol` implementation (for example
    :class:`JsonlFileReceiptStore`) so pending receipts and reconciled dedup
    keys survive restarts. The default :class:`InMemoryReceiptStore` is for
    tests and in-memory fallback only. Audit stores must also honor
    ``dedup_key`` in :meth:`AuditStoreProtocol.write_audit` so a crash
    between the audit write and reconciliation bookkeeping cannot duplicate
    rows after restart.
    """

    def __init__(
        self,
        audit_store: AuditStoreProtocol,
        receipt_store: ReceiptStoreProtocol | None = None,
        *,
        clock: Callable[[], str] | None = None,
    ) -> None:
        self._audit_store = audit_store
        self._receipt_store: ReceiptStoreProtocol = (
            receipt_store
            if receipt_store is not None
            else InMemoryReceiptStore()
        )
        self._clock = format_utc_timestamp if clock is None else clock
        if not callable(self._clock):
            raise TypeError("clock must be callable or None")
        self._state_lock = threading.Lock()
        self._reconcile_lock = threading.Lock()
        self._dedup_locks: dict[str, threading.Lock] = {}
        self._write_failure_count = 0
        self._reconciled_keys: set[str] = set()

    @property
    def write_failure_count(self) -> int:
        """Number of audit write failures observed by this coordinator."""

        with self._state_lock:
            return self._write_failure_count

    @property
    def reconciled_keys(self) -> frozenset[str]:
        """Snapshot of dedup keys already reconciled by this coordinator."""

        with self._state_lock:
            return frozenset(self._reconciled_keys)

    def _dedup_lock_for(self, dedup_key: str) -> threading.Lock:
        with self._state_lock:
            lock = self._dedup_locks.get(dedup_key)
            if lock is None:
                lock = threading.Lock()
                self._dedup_locks[dedup_key] = lock
            return lock

    def _emit_write_failed(self, fields: Mapping[str, Any]) -> None:
        with self._state_lock:
            self._write_failure_count += 1
        try:
            _runtime.emit(
                _AUDIT_COMPONENT,
                _WRITE_FAILED_EVENT,
                level="error",
                message="",
                outcome="failed",
                reason=_WRITE_FAILED_REASON,
                fields=dict(fields),
            )
        except Exception:  # noqa: BLE001 - logging must never propagate
            return

    def _record_write_failure(
        self,
        record: AuditRecord,
        *,
        denied: bool = False,
        stage: str | None = None,
    ) -> None:
        fields: dict[str, Any] = {
            "domain": record.domain,
            "action": record.action,
        }
        if denied:
            fields["denied"] = True
        if stage is not None:
            fields["stage"] = stage
        self._emit_write_failed(fields)

    @staticmethod
    def _safe_rollback(tx: TransactionProtocol) -> None:
        try:
            tx.rollback()
        except Exception:  # noqa: BLE001 - rollback is best effort
            return

    def _save_receipt_safely(self, receipt: AuditReceipt) -> bool:
        try:
            return self._receipt_store.save_receipt(receipt)
        except Exception:  # noqa: BLE001 - never re-run effects on failure
            return False

    def _mark_reconciled_safely(self, dedup_key: str) -> bool:
        try:
            self._receipt_store.mark_reconciled(dedup_key)
            return True
        except Exception:  # noqa: BLE001 - bookkeeping must not rerun effects
            return False

    def _is_reconciled_safely(self, dedup_key: str) -> bool:
        with self._state_lock:
            if dedup_key in self._reconciled_keys:
                return True
        try:
            return bool(self._receipt_store.is_reconciled(dedup_key))
        except Exception:  # noqa: BLE001 - fall back to in-memory state
            return False

    def execute_in_transaction(
        self,
        tx_factory: Callable[[], _TransactionT],
        state_change: Callable[[_TransactionT], object],
        audit_record: AuditRecord,
        *,
        denied: bool = False,
    ) -> bool:
        """Run ``state_change`` and the audit write in one transaction.

        Returns ``True`` when both the state change and audit record commit.
        If the audit write fails, the transaction is rolled back, a safe
        ``audit.write_failed`` event is emitted (including ``denied=True``
        when this call was a denied request), ``write_failure_count`` is
        incremented and ``False`` is returned. A denied request remains
        denied: the failure never relaxes policy or re-runs effects.
        """

        _require_bool("denied", denied)
        tx = tx_factory()
        try:
            state_change(tx)
        except BaseException:
            self._safe_rollback(tx)
            raise

        try:
            self._audit_store.write_audit(audit_record, tx=tx)
        except Exception:  # noqa: BLE001 - audit failure must not propagate
            self._safe_rollback(tx)
            self._record_write_failure(audit_record, denied=denied)
            return False
        except BaseException:
            self._safe_rollback(tx)
            raise

        try:
            tx.commit()
        except BaseException:
            self._safe_rollback(tx)
            raise
        return True

    def record_cross_store(
        self,
        audit_record: AuditRecord,
        *,
        dedup_key: str,
    ) -> bool:
        """Write an audit record across a non-atomic store boundary.

        Returns ``True`` when the audit record was written (or was already
        reconciled). On failure, a non-sensitive :class:`AuditReceipt` is
        saved idempotently by ``dedup_key``, ``audit.write_failed`` is emitted
        and ``write_failure_count`` is incremented. This method never re-runs
        the already completed state change, external effect or slot release.

        The check, audit write and reconciliation marker are serialized per
        ``dedup_key`` so concurrent callers with the same key never append
        duplicate audit rows. Reconciled keys are persisted in the receipt
        store and passed to the audit store as ``dedup_key`` so restarts are
        also idempotent.
        """

        _require_non_empty_str("dedup_key", dedup_key)
        with self._dedup_lock_for(dedup_key):
            if self._is_reconciled_safely(dedup_key):
                return True

            try:
                self._audit_store.write_audit(
                    audit_record,
                    dedup_key=dedup_key,
                )
            except Exception:  # noqa: BLE001 - audit failure must not propagate
                receipt = AuditReceipt(
                    dedup_key=dedup_key,
                    record=audit_record,
                    created_at=self._clock(),
                )
                self._save_receipt_safely(receipt)
                self._record_write_failure(audit_record)
                return False

            self._mark_reconciled_safely(dedup_key)
            with self._state_lock:
                self._reconciled_keys.add(dedup_key)
            return True

    def reconcile_receipts(self) -> AuditReconcileSummary:
        """Replay pending receipts idempotently into the audit store.

        Only the audit write is retried. Domain state changes, external
        effects and slot releases are never re-executed. Reconciled dedup keys
        are remembered so repeated replays never create duplicate audit rows.

        Failures are isolated: a ``list_pending`` error, one receipt's
        reconciliation failure or one receipt's ``mark_reconciled`` error is
        counted in :class:`AuditReconcileSummary` and reported through a safe
        ``audit.write_failed`` event without aborting the remaining receipts.
        """

        reconciled = 0
        failed = 0
        skipped = 0
        with self._reconcile_lock:
            try:
                pending = tuple(self._receipt_store.list_pending())
            except Exception:  # noqa: BLE001 - safe observed failure
                self._emit_write_failed({"stage": "list_pending"})
                return AuditReconcileSummary(
                    reconciled=0,
                    failed=1,
                    skipped=0,
                )

            for receipt in pending:
                with self._dedup_lock_for(receipt.dedup_key):
                    with self._state_lock:
                        already_reconciled = (
                            receipt.dedup_key in self._reconciled_keys
                        )
                    if not already_reconciled:
                        try:
                            already_reconciled = bool(
                                self._receipt_store.is_reconciled(
                                    receipt.dedup_key
                                )
                            )
                        except Exception:  # noqa: BLE001 - observed failure
                            failed += 1
                            self._record_write_failure(
                                receipt.record,
                                stage="is_reconciled",
                            )
                            continue

                    if already_reconciled:
                        if self._mark_reconciled_safely(receipt.dedup_key):
                            skipped += 1
                        else:
                            failed += 1
                            self._record_write_failure(
                                receipt.record,
                                stage="mark_reconciled",
                            )
                        continue

                    try:
                        self._audit_store.write_audit(
                            receipt.record,
                            dedup_key=receipt.dedup_key,
                        )
                    except Exception:  # noqa: BLE001 - replay failure
                        failed += 1
                        self._record_write_failure(receipt.record)
                        continue

                    with self._state_lock:
                        self._reconciled_keys.add(receipt.dedup_key)
                    if not self._mark_reconciled_safely(receipt.dedup_key):
                        failed += 1
                        self._record_write_failure(
                            receipt.record,
                            stage="mark_reconciled",
                        )
                        continue
                    reconciled += 1

        return AuditReconcileSummary(
            reconciled=reconciled,
            failed=failed,
            skipped=skipped,
        )
