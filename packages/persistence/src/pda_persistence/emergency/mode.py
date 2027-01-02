"""Emergency mode coordination, write gates and freshness guards.

The coordinator observes PostgreSQL probe results, transitions to the
encrypted local emergency store on consecutive failures, and fails closed when
ownership, validation or freshness cannot be established.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

from pda_persistence.emergency.schema import (
    CorruptionDetected,
    EmergencyError,
    KeyMismatchError,
    LowDiskError,
    OwnershipUnavailableError,
    PermissionDeniedError,
    SchemaMismatchError,
    UnsafeFilesystemError,
)
from pda_persistence.emergency.store import EmergencyStore, FenceToken

EmergencyMode = Literal["normal", "emergency", "read_only", "recovering", "blocked"]
BannerState = Literal["emergency", "read_only"]


class EmergencyReadOnlyError(Exception):
    """Normal writes are closed while the system is not in normal mode."""


class RemoteExecutionHeldError(Exception):
    """New remote executions are held while ownership or state is uncertain."""


def to_iso(value: datetime) -> str:
    """Return a canonical UTC ISO-8601 timestamp string."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat()


def parse_iso(value: str | None) -> datetime | None:
    """Parse a stored UTC timestamp, returning ``None`` for absent values."""
    if value is None:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _store_is_writer(store: EmergencyStore) -> bool:
    value = getattr(store, "is_writer", None)
    if isinstance(value, bool):
        return value
    return getattr(store, "_writer_lock", None) is not None


def _meta_int(meta: Mapping[str, Any] | None, key: str, default: int = 0) -> int:
    if meta is None:
        return default
    value = meta.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def _meta_text(meta: Mapping[str, Any] | None, key: str) -> str | None:
    if meta is None:
        return None
    value = meta.get(key)
    if value is None:
        return None
    return str(value)


class NormalWriteGate:
    """Open/close gate for normal PostgreSQL writes with quiesce tracking."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._open = True
        self._in_flight = 0

    @property
    def is_open(self) -> bool:
        with self._condition:
            return self._open

    @property
    def in_flight(self) -> int:
        with self._condition:
            return self._in_flight

    def close(self) -> None:
        with self._condition:
            self._open = False

    def open(self) -> None:
        with self._condition:
            self._open = True
            self._condition.notify_all()

    def ensure_open(self) -> None:
        with self._condition:
            if not self._open:
                raise EmergencyReadOnlyError("normal writes are closed")

    @contextmanager
    def write(self) -> Generator[None]:
        with self._condition:
            if not self._open:
                raise EmergencyReadOnlyError("normal writes are closed")
            self._in_flight += 1
        try:
            yield
        finally:
            with self._condition:
                self._in_flight -= 1
                self._condition.notify_all()

    def wait_quiesced(self, timeout: float) -> bool:
        with self._condition:
            return bool(
                self._condition.wait_for(
                    lambda: self._in_flight == 0,
                    timeout=timeout,
                )
            )


class RemoteExecutionGate:
    """Open/close gate for new remote LLM executions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._held = False

    @property
    def is_held(self) -> bool:
        with self._lock:
            return self._held

    @property
    def is_open(self) -> bool:
        with self._lock:
            return not self._held

    def hold(self) -> None:
        with self._lock:
            self._held = True

    def release(self) -> None:
        with self._lock:
            self._held = False

    def ensure_open(self) -> None:
        with self._lock:
            if self._held:
                raise RemoteExecutionHeldError(
                    "remote execution is held during emergency mode"
                )


@dataclass(frozen=True, slots=True)
class FreshnessSnapshot:
    """Timestamps of the last verified auth/policy/settings/secrets state."""

    auth_at: datetime | None = None
    policy_at: datetime | None = None
    settings_at: datetime | None = None
    secrets_at: datetime | None = None
    revoked: bool = False


@dataclass(frozen=True, slots=True)
class FreshnessResult:
    auth_fresh: bool = True
    policy_fresh: bool = True
    settings_fresh: bool = True
    secrets_fresh: bool = True
    revoked: bool = False

    @property
    def ok(self) -> bool:
        return (
            self.auth_fresh
            and self.policy_fresh
            and self.settings_fresh
            and self.secrets_fresh
            and not self.revoked
        )

    @property
    def reason(self) -> str | None:
        if self.revoked:
            return "revoked"
        if not self.auth_fresh:
            return "stale_auth"
        if not self.policy_fresh:
            return "stale_policy"
        if not self.settings_fresh:
            return "stale_settings"
        if not self.secrets_fresh:
            return "stale_secrets"
        return None


class FreshnessGuard:
    """Evaluate auth/policy/settings/secrets freshness against configured ages."""

    def __init__(
        self,
        *,
        max_auth_age: timedelta = timedelta(minutes=5),
        max_policy_age: timedelta = timedelta(minutes=15),
        max_settings_age: timedelta = timedelta(minutes=15),
        max_secrets_age: timedelta = timedelta(minutes=15),
    ) -> None:
        for name, value in (
            ("max_auth_age", max_auth_age),
            ("max_policy_age", max_policy_age),
            ("max_settings_age", max_settings_age),
            ("max_secrets_age", max_secrets_age),
        ):
            if value <= timedelta(0):
                raise ValueError(f"{name} must be positive")
        self._max_auth_age = max_auth_age
        self._max_policy_age = max_policy_age
        self._max_settings_age = max_settings_age
        self._max_secrets_age = max_secrets_age

    def check(
        self,
        snapshot: FreshnessSnapshot,
        *,
        now: datetime | None = None,
    ) -> FreshnessResult:
        current = _as_utc(now or datetime.now(UTC))

        def is_fresh(value: datetime | None, max_age: timedelta) -> bool:
            if value is None:
                return False
            age = current - _as_utc(value)
            return timedelta(0) <= age <= max_age

        return FreshnessResult(
            auth_fresh=is_fresh(snapshot.auth_at, self._max_auth_age),
            policy_fresh=is_fresh(snapshot.policy_at, self._max_policy_age),
            settings_fresh=is_fresh(snapshot.settings_at, self._max_settings_age),
            secrets_fresh=is_fresh(snapshot.secrets_at, self._max_secrets_age),
            revoked=snapshot.revoked,
        )


class EmergencyNotifier(Protocol):
    def notify(
        self,
        event: str,
        *,
        reason: str,
        details: Mapping[str, object] | None = None,
    ) -> None: ...


_SENSITIVE_KEY_PARTS = ("secret", "token", "password", "credential", "api_key")


def _safe_details(details: Mapping[str, object] | None) -> dict[str, object]:
    if not details:
        return {}
    safe: dict[str, object] = {}
    for key, value in details.items():
        lowered = key.lower()
        if any(part in lowered for part in _SENSITIVE_KEY_PARTS):
            continue
        if value is None or isinstance(value, (str, int, float, bool)):
            safe[key] = value
    return safe


class StructuredLogNotifier:
    """Default notifier that emits structured events without secret material."""

    def __init__(self, logger_name: str = "pda_persistence.emergency") -> None:
        self._logger = logging.getLogger(logger_name)

    def notify(
        self,
        event: str,
        *,
        reason: str,
        details: Mapping[str, object] | None = None,
    ) -> None:
        self._logger.warning(
            "emergency_event=%s reason=%s details=%s",
            event,
            reason,
            _safe_details(details),
        )


def _safe_store_reason(exc: BaseException) -> str:
    if isinstance(exc, LowDiskError):
        return "low_disk"
    if isinstance(exc, SchemaMismatchError):
        return "schema_mismatch"
    if isinstance(exc, KeyMismatchError):
        return "key_mismatch"
    if isinstance(exc, CorruptionDetected):
        return "corruption_detected"
    if isinstance(exc, UnsafeFilesystemError):
        return "unsafe_filesystem"
    if isinstance(exc, PermissionDeniedError):
        return "permission_denied"
    if isinstance(exc, OwnershipUnavailableError):
        return "ownership_unavailable"
    if isinstance(exc, EmergencyError):
        return "store_error"
    return "store_validation_failed"


def _recovery_failure_reason(exc: BaseException) -> str:
    """Map a persisted-recovery failure to a bounded fail-closed reason."""
    if isinstance(exc, EmergencyError):
        return _safe_store_reason(exc)
    return "ownership_unknown"


@dataclass(frozen=True, slots=True)
class EmergencyStatus:
    mode: EmergencyMode = "normal"
    banner: BannerState | None = None
    writable: bool = False
    owner_epoch: int = 0
    snapshot_version: int = 0
    snapshot_at: datetime | None = None
    journal_sequence: int = 0
    journal_available: bool = False
    auth_fresh: bool = True
    policy_fresh: bool = True
    settings_fresh: bool = True
    secrets_fresh: bool = True
    reason: str | None = None


class EmergencyCoordinator:
    """Observe PostgreSQL failures and coordinate emergency mode transitions."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        recovery_threshold: int = 2,
        quiesce_timeout: float = 5.0,
        store_factory: Callable[[], EmergencyStore] | None = None,
        store: EmergencyStore | None = None,
        freshness_guard: FreshnessGuard | None = None,
        freshness_provider: Callable[[], FreshnessSnapshot] | None = None,
        normal_write_gate: NormalWriteGate | None = None,
        remote_execution_gate: RemoteExecutionGate | None = None,
        notifier: EmergencyNotifier | None = None,
        writer_id: str | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if recovery_threshold < 1:
            raise ValueError("recovery_threshold must be >= 1")
        if quiesce_timeout < 0:
            raise ValueError("quiesce_timeout must be >= 0")
        if store_factory is not None and store is not None:
            raise ValueError("pass either store_factory or store, not both")
        initial_store: EmergencyStore | None = None
        if store_factory is not None:
            self._store_factory: Callable[[], EmergencyStore] = store_factory
        elif store is not None:
            provided_store: EmergencyStore = store
            self._store_factory = lambda: provided_store
            initial_store = provided_store
        else:
            raise ValueError("store_factory or store is required")
        self._failure_threshold = failure_threshold
        self._recovery_threshold = recovery_threshold
        self._quiesce_timeout = quiesce_timeout
        self._normal_gate = normal_write_gate or NormalWriteGate()
        self._remote_gate = remote_execution_gate or RemoteExecutionGate()
        self._freshness_guard = freshness_guard or FreshnessGuard()
        self._freshness_provider = freshness_provider
        self._notifier: EmergencyNotifier = notifier or StructuredLogNotifier()
        self._writer_id = writer_id or f"pid-{os.getpid()}"
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = threading.RLock()
        self._consecutive_pg_failures = 0
        self._consecutive_pg_successes = 0
        self._mode: EmergencyMode = "normal"
        self._reason: str | None = None
        self._store: EmergencyStore | None = initial_store
        self._fence: FenceToken | None = None
        self._meta: dict[str, Any] | None = None
        self._freshness = FreshnessResult()
        self._replay_report: object | None = None

    # ------------------------------------------------------------------
    # Public accessors
    # ------------------------------------------------------------------
    @property
    def mode(self) -> EmergencyMode:
        with self._lock:
            return self._mode

    @property
    def store(self) -> EmergencyStore | None:
        with self._lock:
            return self._store

    @property
    def fence(self) -> FenceToken | None:
        with self._lock:
            return self._fence

    @property
    def normal_write_gate(self) -> NormalWriteGate:
        return self._normal_gate

    @property
    def remote_execution_gate(self) -> RemoteExecutionGate:
        return self._remote_gate

    @property
    def journal_available(self) -> bool:
        with self._lock:
            return self._journal_available_locked()

    def _journal_available_locked(self) -> bool:
        return (
            self._mode == "emergency"
            and self._store is not None
            and _store_is_writer(self._store)
            and self._fence is not None
        )

    # ------------------------------------------------------------------
    # Probe recording and transitions
    # ------------------------------------------------------------------
    def record_pg_result(self, ok: bool) -> None:
        with self._lock:
            if not ok:
                self._consecutive_pg_failures += 1
                self._consecutive_pg_successes = 0
                if (
                    self._mode == "normal"
                    and self._consecutive_pg_failures >= self._failure_threshold
                ):
                    self._enter_emergency_locked()
                return
            self._consecutive_pg_failures = 0
            if self._mode not in ("emergency", "read_only"):
                self._consecutive_pg_successes = 0
                return
            self._consecutive_pg_successes += 1
            if self._consecutive_pg_successes < self._recovery_threshold:
                return
            journal_sequence = self._read_journal_sequence_locked()
            if self._store is None or journal_sequence == 0:
                self._return_to_normal_locked(
                    now=self._clock(),
                    reason="postgres_recovered",
                )
            else:
                self._enter_recovering_locked()

    def _read_journal_sequence_locked(self) -> int | None:
        store = self._store
        if store is None:
            return None
        try:
            meta = store.read_meta()
        except Exception:  # noqa: BLE001 - unreadable meta cannot prove a clean exit
            return None
        self._meta = meta
        return _meta_int(meta, "journal_sequence")

    def _enter_recovering_locked(self) -> None:
        self._normal_gate.close()
        self._remote_gate.hold()
        self._mode = "recovering"
        self._reason = "journal_replay_pending"
        self._fence = None
        self._consecutive_pg_successes = 0
        store = self._store
        if store is not None and _store_is_writer(store):
            with suppress(Exception):
                store.update_meta(mode="recovering")
        self.notify(
            "emergency_recovering",
            reason="journal_replay_pending",
        )

    def _return_to_normal_locked(
        self,
        *,
        now: datetime | None,
        reason: str,
    ) -> None:
        recovered_at = to_iso(_as_utc(now or self._clock()))
        store = self._store
        if store is not None and _store_is_writer(store):
            with suppress(Exception):
                store.update_meta(
                    mode="normal",
                    last_sync_at=recovered_at,
                    updated_at=recovered_at,
                )
        self._mode = "normal"
        self._reason = None
        self._fence = None
        self._freshness = FreshnessResult()
        self._consecutive_pg_successes = 0
        self._normal_gate.open()
        self._remote_gate.release()
        self._notifier.notify(
            "emergency_recovered",
            reason=reason,
            details={"recovered_at": recovered_at},
        )

    def complete_recovery(
        self,
        now: datetime | None = None,
    ) -> EmergencyStatus:
        """Finish recovery after the emergency journal has been replayed."""
        with self._lock:
            if self._mode != "recovering":
                return self._status_locked()
            self._return_to_normal_locked(now=now, reason="replay_complete")
            return self._status_locked()

    @property
    def replay_report(self) -> object | None:
        with self._lock:
            return self._replay_report

    def notify(
        self,
        event: str,
        *,
        reason: str,
        details: Mapping[str, object] | None = None,
    ) -> None:
        """Forward an event to the notifier without letting it break recovery."""
        safe_details = None if details is None else _safe_details(details)
        with suppress(Exception):
            self._notifier.notify(event, reason=reason, details=safe_details)

    def record_replay_report(
        self,
        report: object,
        *,
        reason: str | None = None,
    ) -> None:
        """Store the latest replay report without opening the gates."""
        with self._lock:
            self._replay_report = report
            if self._mode == "recovering" and reason is not None:
                self._reason = reason

    def resume_persisted_recovery(self) -> EmergencyStatus:
        """Re-enter recovering mode when a restart left replay pending."""
        with self._lock:
            store = self._store
            temporary = False
            if store is None:
                try:
                    store = self._store_factory()
                except Exception as exc:  # noqa: BLE001 - unknown state must fail closed
                    self._enter_blocked_locked(
                        reason=_recovery_failure_reason(exc),
                        notify_event="emergency_recovery_blocked",
                    )
                    return self._status_locked()
                temporary = True
            try:
                meta = store.read_meta()
            except Exception as exc:  # noqa: BLE001 - unreadable meta must fail closed
                if temporary:
                    with suppress(Exception):
                        store.close()
                self._enter_blocked_locked(
                    reason=_recovery_failure_reason(exc),
                    notify_event="emergency_recovery_blocked",
                )
                return self._status_locked()
            self._meta = meta
            persisted_mode = _meta_text(meta, "mode")
            if persisted_mode == "blocked":
                self._store = store
                self._enter_blocked_locked(
                    reason="persisted_blocked",
                    notify_event="emergency_recovery_blocked",
                )
                return self._status_locked()
            if persisted_mode == "recovering" or (
                persisted_mode == "emergency"
                and _meta_int(meta, "journal_sequence") > 0
            ):
                self._store = store
                self._enter_recovering_locked()
                return self._status_locked()
            if temporary:
                with suppress(Exception):
                    store.close()
            return self._status_locked()

    def record_redis_result(self, ok: bool) -> None:
        """Redis failures alone never enter emergency mode."""
        del ok

    def _enter_emergency_locked(self) -> None:
        self._normal_gate.close()
        if not self._normal_gate.wait_quiesced(self._quiesce_timeout):
            self._enter_read_only_locked(
                reason="quiesce_timeout",
                notify_event="emergency_read_only",
            )
            return
        try:
            store = self._store_factory()
        except OwnershipUnavailableError:
            self._enter_read_only_locked(
                reason="ownership_unknown",
                notify_event="emergency_read_only",
            )
            return
        except Exception as exc:  # noqa: BLE001 - any store failure must fail closed
            self._enter_blocked_locked(
                reason=_safe_store_reason(exc),
                notify_event="emergency_blocked",
            )
            return
        self._store = store
        if not _store_is_writer(store):
            self._enter_read_only_locked(
                reason="ownership_unknown",
                notify_event="emergency_read_only",
            )
            return
        freshness = self._evaluate_freshness()
        self._freshness = freshness
        if not freshness.ok:
            with suppress(Exception):
                store.update_meta(mode="blocked")
            self._enter_blocked_locked(
                reason=freshness.reason or "stale_state",
                notify_event="emergency_blocked",
            )
            return
        try:
            fence = store.claim_epoch(self._writer_id)
        except Exception as exc:  # noqa: BLE001 - claim failure must fail closed
            self._enter_blocked_locked(
                reason=_safe_store_reason(exc),
                notify_event="emergency_blocked",
            )
            return
        self._fence = fence
        self._mode = "emergency"
        self._reason = "postgres_unavailable"
        try:
            self._meta = store.read_meta()
        except Exception:  # noqa: BLE001 - status falls back to cached meta
            self._meta = None
        self._notifier.notify(
            "emergency_entered",
            reason="postgres_unavailable",
            details={
                "owner_epoch": fence.owner_epoch,
                "writer_id": fence.writer_id,
            },
        )

    def _enter_read_only_locked(self, *, reason: str, notify_event: str) -> None:
        self._normal_gate.close()
        self._remote_gate.hold()
        self._mode = "read_only"
        self._reason = reason
        self._fence = None
        self._notifier.notify(notify_event, reason=reason)

    def _enter_blocked_locked(self, *, reason: str, notify_event: str) -> None:
        self._normal_gate.close()
        self._remote_gate.hold()
        self._mode = "blocked"
        self._reason = reason
        self._fence = None
        self.notify(notify_event, reason=reason)

    def _freshness_from_store(self) -> FreshnessSnapshot:
        store = self._store
        if store is None:
            return FreshnessSnapshot()
        try:
            meta = store.read_meta()
            return FreshnessSnapshot(
                auth_at=parse_iso(_meta_text(meta, "auth_checked_at")),
                policy_at=parse_iso(_meta_text(meta, "policy_checked_at")),
                settings_at=parse_iso(_meta_text(meta, "settings_checked_at")),
                secrets_at=parse_iso(_meta_text(meta, "secret_checked_at")),
            )
        except Exception:  # noqa: BLE001 - missing/bad metadata must fail closed
            return FreshnessSnapshot()

    def _evaluate_freshness(self) -> FreshnessResult:
        now = self._clock()
        if self._freshness_provider is None:
            snapshot = self._freshness_from_store()
        else:
            try:
                snapshot = self._freshness_provider()
            except Exception:  # noqa: BLE001 - freshness failure must fail closed
                return FreshnessResult(
                    auth_fresh=False,
                    policy_fresh=False,
                    settings_fresh=False,
                    secrets_fresh=False,
                )
        return self._freshness_guard.check(snapshot, now=now)

    def fail_closed(self, reason: str) -> None:
        with self._lock:
            self._normal_gate.close()
            self._remote_gate.hold()
            self._mode = "blocked"
            self._reason = reason or "fail_closed"
            self._fence = None
            if self._store is not None and _store_is_writer(self._store):
                with suppress(Exception):
                    self._store.update_meta(mode="blocked")
            self._notifier.notify(
                "emergency_fail_closed",
                reason=self._reason,
            )

    def refresh(self) -> EmergencyStatus:
        with self._lock:
            if self._mode == "normal":
                return self._status_locked()
            if self._store is not None:
                try:
                    self._store.verify_integrity()
                except Exception as exc:  # noqa: BLE001 - revalidation must fail closed
                    self._enter_blocked_locked(
                        reason=_safe_store_reason(exc),
                        notify_event="emergency_blocked",
                    )
                    return self._status_locked()
            freshness = self._evaluate_freshness()
            self._freshness = freshness
            if not freshness.ok:
                if self._mode != "blocked":
                    self.fail_closed(freshness.reason or "stale_state")
                return self._status_locked()
            if self._mode == "emergency":
                if self._store is None or self._fence is None:
                    self._enter_read_only_locked(
                        reason="ownership_unknown",
                        notify_event="emergency_read_only",
                    )
                    return self._status_locked()
                try:
                    meta = self._store.read_meta()
                except Exception:  # noqa: BLE001 - unreadable store must fail closed
                    self._enter_blocked_locked(
                        reason="store_read_failed",
                        notify_event="emergency_blocked",
                    )
                    return self._status_locked()
                if (
                    _meta_int(meta, "owner_epoch") != self._fence.owner_epoch
                    or _meta_text(meta, "writer_id") != self._fence.writer_id
                ):
                    self._enter_read_only_locked(
                        reason="stale_epoch",
                        notify_event="emergency_read_only",
                    )
                    return self._status_locked()
                self._meta = meta
            elif self._mode == "read_only" and self._store is not None:
                with suppress(Exception):
                    self._meta = self._store.read_meta()
            return self._status_locked()

    def status(self) -> EmergencyStatus:
        with self._lock:
            return self._status_locked()

    def _status_locked(self) -> EmergencyStatus:
        meta = self._meta
        if self._store is not None:
            with suppress(Exception):
                meta = self._store.read_meta()
                self._meta = meta
        owner_epoch = _meta_int(meta, "owner_epoch")
        snapshot_version = _meta_int(meta, "last_snapshot_version")
        snapshot_at = parse_iso(_meta_text(meta, "last_snapshot_at"))
        journal_sequence = _meta_int(meta, "journal_sequence")
        if self._mode == "emergency":
            banner: BannerState | None = "emergency"
            writable = (
                self._store is not None
                and _store_is_writer(self._store)
                and self._fence is not None
            )
        elif self._mode in ("read_only", "blocked", "recovering"):
            banner = "read_only"
            writable = False
        elif self._mode == "normal":
            banner = None
            writable = self._normal_gate.is_open
        else:
            banner = None
            writable = False
        return EmergencyStatus(
            mode=self._mode,
            banner=banner,
            writable=writable,
            owner_epoch=owner_epoch,
            snapshot_version=snapshot_version,
            snapshot_at=snapshot_at,
            journal_sequence=journal_sequence,
            journal_available=self._journal_available_locked(),
            auth_fresh=self._freshness.auth_fresh,
            policy_fresh=self._freshness.policy_fresh,
            settings_fresh=self._freshness.settings_fresh,
            secrets_fresh=self._freshness.secrets_fresh,
            reason=self._reason,
        )
