"""Idempotent emergency journal replay and safe return to normal operation.

The replayer freezes the journal boundary, applies tombstones and revocations
before any upsert, skips operations already applied on the target, refuses to
overwrite conflicting versions or resurrect tombstoned entities, and only
clears the journal and opens the normal gates after verification, snapshot
rebuild and resync succeed.

Measured RPO is the span between the last successful PostgreSQL sync
(``last_sync_at``) and the newest journaled change. The loss window is the
span between that sync and replay start, i.e. the interval during which
changes existed only in the emergency store. RTO is the replay duration.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, Protocol

from pda_persistence.emergency.journal import EmergencyJournal, JournalEntry
from pda_persistence.emergency.mode import EmergencyCoordinator, parse_iso
from pda_persistence.emergency.schema import CorruptionDetected, EmergencyError
from pda_persistence.emergency.snapshot import (
    TRANSIENT_MEDIA_ENTITIES,
    SnapshotEntity,
    SnapshotProjector,
)
from pda_persistence.emergency.store import EmergencyStore

type ReplayStatus = Literal["completed", "degraded", "failed"]
type ReceiptState = Literal["completed", "unknown", "not_started"]

_REVOCATION_ENTITY_TYPES: frozenset[str] = frozenset({"revocation", "auth_revocation"})
_EXTERNAL_ACTION_TYPES: frozenset[str] = frozenset({"ack", "receipt"})


@dataclass(frozen=True, slots=True)
class ReplayConflict:
    sequence: int
    operation_id: str
    entity_type: str
    entity_id: str
    expected_version: int
    target_version: int
    reason: str


@dataclass(frozen=True, slots=True)
class UnknownEffect:
    sequence: int
    operation_id: str
    entity_type: str
    entity_id: str
    action: str


@dataclass(frozen=True, slots=True)
class ReplayVerification:
    ok: bool
    checksum_verified: bool
    counts: Mapping[str, int] = field(default_factory=dict)
    violations: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ReplayReport:
    status: ReplayStatus
    frozen_sequence: int
    applied_count: int
    skipped_duplicate_count: int
    tombstone_first_count: int
    conflicts: tuple[ReplayConflict, ...]
    unknown_effects: tuple[UnknownEffect, ...]
    checksum_verified: bool
    measured_rpo_seconds: float
    measured_rto_seconds: float
    loss_window_seconds: float
    skipped_tombstoned_count: int = 0
    verification_errors: tuple[str, ...] = ()
    failure_reason: str | None = None
    started_at: datetime | None = None
    completed_at: datetime | None = None
    snapshot_version: int | None = None


class ReplayTarget(Protocol):
    """Operations the replay needs from the normal PostgreSQL-side store."""

    def stabilize(self) -> None: ...

    def applied_operations(self) -> frozenset[str]: ...

    def get_version(self, entity_type: str, entity_id: str) -> tuple[int, bool]: ...

    def apply_revocation(self, entry: JournalEntry) -> None: ...

    def apply_delete(self, entry: JournalEntry) -> None: ...

    def receipt_state(self, entry: JournalEntry) -> ReceiptState: ...

    def record_receipt(self, entry: JournalEntry) -> None: ...

    def apply_upsert(self, entry: JournalEntry) -> None: ...

    def verify(
        self,
        expected_applied: int,
        frozen_sequence: int,
    ) -> ReplayVerification: ...

    def snapshot_entities(self) -> Iterable[SnapshotEntity]: ...

    def emit_resync(self, frozen_sequence: int, snapshot_version: int) -> None: ...


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _seconds_between(earlier: datetime | None, later: datetime | None) -> float:
    if earlier is None or later is None:
        return 0.0
    return max(0.0, (_as_utc(later) - _as_utc(earlier)).total_seconds())


def split_transient_entries(
    entries: Sequence[JournalEntry],
) -> tuple[list[JournalEntry], list[UnknownEffect]]:
    """Separate legacy transient media entries from replayable journal entries.

    Audio, timing and staging entries must never be replayed into the normal
    store.  They are reported as unknown effects so replay degrades safely and
    keeps the recovery gates closed instead of re-emitting old media.
    """
    replayable: list[JournalEntry] = []
    transient: list[UnknownEffect] = []
    for entry in entries:
        if entry.entity_type in TRANSIENT_MEDIA_ENTITIES:
            transient.append(
                UnknownEffect(
                    sequence=entry.sequence,
                    operation_id=entry.operation_id,
                    entity_type=entry.entity_type,
                    entity_id=entry.entity_id,
                    action=entry.action,
                )
            )
        else:
            replayable.append(entry)
    return replayable, transient


def _report_details(report: ReplayReport) -> dict[str, object]:
    details: dict[str, object] = {
        "frozen_sequence": report.frozen_sequence,
        "applied_count": report.applied_count,
        "skipped_duplicate_count": report.skipped_duplicate_count,
        "tombstone_first_count": report.tombstone_first_count,
        "skipped_tombstoned_count": report.skipped_tombstoned_count,
        "conflict_count": len(report.conflicts),
        "unknown_effect_count": len(report.unknown_effects),
        "checksum_verified": report.checksum_verified,
        "measured_rpo_seconds": report.measured_rpo_seconds,
        "measured_rto_seconds": report.measured_rto_seconds,
        "loss_window_seconds": report.loss_window_seconds,
    }
    if report.snapshot_version is not None:
        details["snapshot_version"] = report.snapshot_version
    if report.failure_reason is not None:
        details["failure_reason"] = report.failure_reason
    return details


class JournalReplayer:
    """Replay the frozen emergency journal window exactly once."""

    def __init__(
        self,
        store: EmergencyStore,
        journal: EmergencyJournal,
        projector: SnapshotProjector,
        coordinator: EmergencyCoordinator,
        target: ReplayTarget,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._store = store
        self._journal = journal
        self._projector = projector
        self._coordinator = coordinator
        self._target = target
        self._clock = clock or (lambda: datetime.now(UTC))

    def replay(self) -> ReplayReport:
        meta = self._store.read_meta()
        if self._coordinator.mode != "recovering" or meta.get("mode") != "recovering":
            raise EmergencyError("journal replay requires recovering mode")
        started_at = _as_utc(self._clock())
        raw_sequence = meta.get("journal_sequence", 0)
        frozen_sequence = (
            raw_sequence
            if isinstance(raw_sequence, int) and not isinstance(raw_sequence, bool)
            else 0
        )
        raw_last_sync = meta.get("last_sync_at")
        last_sync = parse_iso(raw_last_sync if isinstance(raw_last_sync, str) else None)
        loss_window_seconds = _seconds_between(last_sync, started_at)

        applied_count = 0
        skipped_duplicate_count = 0
        tombstone_first_count = 0
        skipped_tombstoned_count = 0
        conflicts: list[ReplayConflict] = []
        unknown_effects: list[UnknownEffect] = []
        verification_errors: tuple[str, ...] = ()
        measured_rpo_seconds = 0.0

        def fail(
            status: ReplayStatus,
            reason: str,
            *,
            checksum: bool = False,
            completed_at: datetime | None = None,
        ) -> ReplayReport:
            finished_at = (
                _as_utc(self._clock()) if completed_at is None else completed_at
            )
            report = ReplayReport(
                status=status,
                frozen_sequence=frozen_sequence,
                applied_count=applied_count,
                skipped_duplicate_count=skipped_duplicate_count,
                tombstone_first_count=tombstone_first_count,
                conflicts=tuple(conflicts),
                unknown_effects=tuple(unknown_effects),
                checksum_verified=checksum,
                measured_rpo_seconds=measured_rpo_seconds,
                measured_rto_seconds=_seconds_between(started_at, finished_at),
                loss_window_seconds=loss_window_seconds,
                skipped_tombstoned_count=skipped_tombstoned_count,
                verification_errors=verification_errors,
                failure_reason=reason,
                started_at=started_at,
                completed_at=finished_at,
                snapshot_version=None,
            )
            self._coordinator.record_replay_report(report, reason=reason)
            event = (
                "emergency_replay_failed"
                if status == "failed"
                else "emergency_replay_degraded"
            )
            self._coordinator.notify(
                event,
                reason=reason,
                details=_report_details(report),
            )
            return report

        try:
            self._target.stabilize()
        except Exception:  # noqa: BLE001 - stabilization failure must keep gates closed
            return fail("failed", "stabilization_failed")

        try:
            entries = self._journal.entries_through(frozen_sequence)
            if entries:
                expected_sequences = list(
                    range(entries[0].sequence, entries[-1].sequence + 1)
                )
                if [entry.sequence for entry in entries] != expected_sequences:
                    raise CorruptionDetected("journal sequence gap detected")
                if entries[-1].sequence != frozen_sequence:
                    raise CorruptionDetected(
                        "journal does not end at the frozen sequence"
                    )
        except CorruptionDetected:
            return fail("failed", "corruption_detected", checksum=False)
        except Exception:  # noqa: BLE001 - unreadable journal must keep gates closed
            return fail("failed", "journal_read_failed")

        measured_rpo_seconds = _seconds_between(
            last_sync,
            entries[-1].created_at if entries else None,
        )

        entries, transient_unknown_effects = split_transient_entries(entries)
        unknown_effects.extend(transient_unknown_effects)

        try:
            already_applied = self._target.applied_operations()
        except Exception:  # noqa: BLE001 - unknown target state must not clear journal
            return fail("failed", "target_state_unavailable")

        seen_operations: set[str] = set()
        external_entries = [
            entry for entry in entries if entry.action in _EXTERNAL_ACTION_TYPES
        ]
        external_sequences = {entry.sequence for entry in external_entries}
        tombstone_entries = [
            entry
            for entry in entries
            if entry.sequence not in external_sequences
            and (
                entry.action == "delete"
                or entry.tombstone
                or entry.entity_type in _REVOCATION_ENTITY_TYPES
            )
        ]
        tombstone_sequences = {entry.sequence for entry in tombstone_entries}
        upsert_entries = [
            entry
            for entry in entries
            if entry.sequence not in external_sequences
            and entry.sequence not in tombstone_sequences
        ]

        # Phase A: tombstones and revocations win, in relative sequence order.
        tombstoned_keys: set[tuple[str, str]] = set()
        try:
            for entry in tombstone_entries:
                key = (entry.entity_type, entry.entity_id)
                if (
                    entry.operation_id in seen_operations
                    or entry.operation_id in already_applied
                ):
                    skipped_duplicate_count += 1
                    seen_operations.add(entry.operation_id)
                    tombstoned_keys.add(key)
                    continue
                target_version, target_tombstoned = self._target.get_version(
                    entry.entity_type, entry.entity_id
                )
                if target_tombstoned:
                    skipped_duplicate_count += 1
                    seen_operations.add(entry.operation_id)
                    tombstoned_keys.add(key)
                    continue
                if target_version > entry.expected_version:
                    conflicts.append(
                        ReplayConflict(
                            sequence=entry.sequence,
                            operation_id=entry.operation_id,
                            entity_type=entry.entity_type,
                            entity_id=entry.entity_id,
                            expected_version=entry.expected_version,
                            target_version=target_version,
                            reason="version_ahead",
                        )
                    )
                    seen_operations.add(entry.operation_id)
                    continue
                if entry.entity_type in _REVOCATION_ENTITY_TYPES:
                    self._target.apply_revocation(entry)
                else:
                    self._target.apply_delete(entry)
                applied_count += 1
                tombstone_first_count += 1
                seen_operations.add(entry.operation_id)
                tombstoned_keys.add(key)
        except Exception:  # noqa: BLE001 - partial apply must keep gates closed
            return fail("failed", "apply_failed")

        # Phase B: reconcile external effects without re-executing them.
        try:
            for entry in external_entries:
                if (
                    entry.operation_id in seen_operations
                    or entry.operation_id in already_applied
                ):
                    skipped_duplicate_count += 1
                    seen_operations.add(entry.operation_id)
                    continue
                state = self._target.receipt_state(entry)
                if state == "completed":
                    skipped_duplicate_count += 1
                    seen_operations.add(entry.operation_id)
                elif state == "unknown":
                    unknown_effects.append(
                        UnknownEffect(
                            sequence=entry.sequence,
                            operation_id=entry.operation_id,
                            entity_type=entry.entity_type,
                            entity_id=entry.entity_id,
                            action=entry.action,
                        )
                    )
                    seen_operations.add(entry.operation_id)
                else:
                    self._target.record_receipt(entry)
                    applied_count += 1
                    seen_operations.add(entry.operation_id)
        except Exception:  # noqa: BLE001 - partial apply must keep gates closed
            return fail("failed", "apply_failed")

        # Phase C: remaining upserts, never overwriting or resurrecting.
        try:
            for entry in upsert_entries:
                key = (entry.entity_type, entry.entity_id)
                if key in tombstoned_keys:
                    skipped_tombstoned_count += 1
                    continue
                if (
                    entry.operation_id in seen_operations
                    or entry.operation_id in already_applied
                ):
                    skipped_duplicate_count += 1
                    seen_operations.add(entry.operation_id)
                    continue
                target_version, target_tombstoned = self._target.get_version(
                    entry.entity_type, entry.entity_id
                )
                if target_tombstoned:
                    conflicts.append(
                        ReplayConflict(
                            sequence=entry.sequence,
                            operation_id=entry.operation_id,
                            entity_type=entry.entity_type,
                            entity_id=entry.entity_id,
                            expected_version=entry.expected_version,
                            target_version=target_version,
                            reason="tombstoned",
                        )
                    )
                    seen_operations.add(entry.operation_id)
                    continue
                if target_version != entry.expected_version:
                    conflicts.append(
                        ReplayConflict(
                            sequence=entry.sequence,
                            operation_id=entry.operation_id,
                            entity_type=entry.entity_type,
                            entity_id=entry.entity_id,
                            expected_version=entry.expected_version,
                            target_version=target_version,
                            reason="version_mismatch",
                        )
                    )
                    seen_operations.add(entry.operation_id)
                    continue
                self._target.apply_upsert(entry)
                applied_count += 1
                seen_operations.add(entry.operation_id)
        except Exception:  # noqa: BLE001 - partial apply must keep gates closed
            return fail("failed", "apply_failed")

        if conflicts or unknown_effects:
            reason = "conflicts_detected" if conflicts else "unknown_effects"
            return fail("degraded", reason)

        # Phase D: verification, snapshot rebuild, resync, clear and return.
        try:
            verification = self._target.verify(
                expected_applied=applied_count,
                frozen_sequence=frozen_sequence,
            )
        except Exception:  # noqa: BLE001 - verification failure must keep gates closed
            return fail("degraded", "verification_failed")
        verification_errors = tuple(verification.violations)
        if not verification.ok or not verification.checksum_verified:
            return fail(
                "degraded",
                "verification_failed",
                checksum=verification.checksum_verified,
            )

        completed_at = _as_utc(self._clock())
        try:
            summary = self._projector.rebuild(
                self._target.snapshot_entities(),
                now=completed_at,
            )
        except Exception:  # noqa: BLE001 - failed rebuild must keep gates closed
            return fail(
                "failed",
                "snapshot_rebuild_failed",
                completed_at=completed_at,
            )
        try:
            self._target.emit_resync(
                frozen_sequence=frozen_sequence,
                snapshot_version=summary.snapshot_version,
            )
        except Exception:  # noqa: BLE001 - failed resync must keep gates closed
            return fail("failed", "resync_failed", completed_at=completed_at)
        try:
            self._journal.clear_through(frozen_sequence)
        except Exception:  # noqa: BLE001 - un-cleared journal must keep gates closed
            return fail("failed", "journal_clear_failed", completed_at=completed_at)
        try:
            self._coordinator.complete_recovery(now=completed_at)
        except Exception:  # noqa: BLE001 - failed completion must keep gates closed
            return fail("failed", "completion_failed", completed_at=completed_at)

        report = ReplayReport(
            status="completed",
            frozen_sequence=frozen_sequence,
            applied_count=applied_count,
            skipped_duplicate_count=skipped_duplicate_count,
            tombstone_first_count=tombstone_first_count,
            conflicts=tuple(conflicts),
            unknown_effects=tuple(unknown_effects),
            checksum_verified=verification.checksum_verified,
            measured_rpo_seconds=measured_rpo_seconds,
            measured_rto_seconds=_seconds_between(started_at, completed_at),
            loss_window_seconds=loss_window_seconds,
            skipped_tombstoned_count=skipped_tombstoned_count,
            verification_errors=verification_errors,
            failure_reason=None,
            started_at=started_at,
            completed_at=completed_at,
            snapshot_version=summary.snapshot_version,
        )
        self._coordinator.record_replay_report(report)
        self._coordinator.notify(
            "emergency_replay_completed",
            reason="replay_complete",
            details=_report_details(report),
        )
        return report
