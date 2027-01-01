"""Emergency journal replay and safe recovery tests (Issue #38)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert, select

from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_null_pool_engine
from pda_persistence.emergency import (
    CorruptionDetected,
    EmergencyCipher,
    EmergencyCoordinator,
    EmergencyError,
    EmergencyJournal,
    EmergencyStatus,
    EmergencyStore,
    FenceToken,
    FreshnessSnapshot,
    JournalEntry,
    JournalFrozenError,
    JournalReplayer,
    KeyMismatchError,
    PostgresReplayTarget,
    ReceiptState,
    ReplayConflict,
    ReplayStatus,
    ReplayVerification,
    SnapshotEntity,
    SnapshotProjector,
    UnknownEffect,
    to_iso,
)
from pda_persistence.schema import outbox, owner

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)


class RecordingNotifier:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, dict[str, object]]] = []

    def notify(
        self,
        event: str,
        *,
        reason: str,
        details: Mapping[str, object] | None = None,
    ) -> None:
        self.events.append((event, reason, dict(details or {})))


class SequenceClock:
    def __init__(self, *times: datetime) -> None:
        self._times = list(times)
        self._index = 0

    def __call__(self) -> datetime:
        if self._index < len(self._times):
            value = self._times[self._index]
        else:
            value = self._times[-1]
        self._index += 1
        return value


class FakeTarget:
    def __init__(self) -> None:
        self.versions: dict[tuple[str, str], tuple[int, bool]] = {}
        self.applied: set[str] = set()
        self.calls: list[tuple[str, int]] = []
        self.revocations: list[JournalEntry] = []
        self.deletes: list[JournalEntry] = []
        self.upserts: list[JournalEntry] = []
        self.recorded_receipts: list[JournalEntry] = []
        self.receipt_states: dict[str, ReceiptState] = {}
        self.resyncs: list[tuple[int, int]] = []
        self.snapshot: list[SnapshotEntity] = []
        self.verification = ReplayVerification(ok=True, checksum_verified=True)
        self.verify_calls: list[tuple[int, int]] = []
        self.stabilize_error: Exception | None = None
        self.applied_operations_error: Exception | None = None
        self.verify_error: Exception | None = None
        self.apply_error: Exception | None = None
        self.record_receipt_error: Exception | None = None
        self.snapshot_entities_error: Exception | None = None
        self.resync_error: Exception | None = None

    def stabilize(self) -> None:
        if self.stabilize_error is not None:
            raise self.stabilize_error
        self.calls.append(("stabilize", 0))

    def applied_operations(self) -> frozenset[str]:
        if self.applied_operations_error is not None:
            raise self.applied_operations_error
        return frozenset(self.applied)

    def get_version(self, entity_type: str, entity_id: str) -> tuple[int, bool]:
        return self.versions.get((entity_type, entity_id), (0, False))

    def apply_revocation(self, entry: JournalEntry) -> None:
        if self.apply_error is not None:
            raise self.apply_error
        self.revocations.append(entry)
        self.applied.add(entry.operation_id)
        self.versions[(entry.entity_type, entry.entity_id)] = (
            entry.new_version,
            True,
        )
        self.calls.append(("apply_revocation", entry.sequence))

    def apply_delete(self, entry: JournalEntry) -> None:
        if self.apply_error is not None:
            raise self.apply_error
        self.deletes.append(entry)
        self.applied.add(entry.operation_id)
        self.versions[(entry.entity_type, entry.entity_id)] = (
            entry.new_version,
            True,
        )
        self.calls.append(("apply_delete", entry.sequence))

    def receipt_state(self, entry: JournalEntry) -> ReceiptState:
        return self.receipt_states.get(entry.operation_id, "not_started")

    def record_receipt(self, entry: JournalEntry) -> None:
        if self.record_receipt_error is not None:
            raise self.record_receipt_error
        self.recorded_receipts.append(entry)
        self.applied.add(entry.operation_id)
        self.calls.append(("record_receipt", entry.sequence))

    def apply_upsert(self, entry: JournalEntry) -> None:
        if self.apply_error is not None:
            raise self.apply_error
        self.upserts.append(entry)
        self.applied.add(entry.operation_id)
        self.versions[(entry.entity_type, entry.entity_id)] = (
            entry.new_version,
            False,
        )
        self.calls.append(("apply_upsert", entry.sequence))

    def verify(self, expected_applied: int, frozen_sequence: int) -> ReplayVerification:
        self.verify_calls.append((expected_applied, frozen_sequence))
        if self.verify_error is not None:
            raise self.verify_error
        return self.verification

    def snapshot_entities(self) -> Iterable[SnapshotEntity]:
        if self.snapshot_entities_error is not None:
            raise self.snapshot_entities_error
        return list(self.snapshot)

    def emit_resync(self, frozen_sequence: int, snapshot_version: int) -> None:
        if self.resync_error is not None:
            raise self.resync_error
        self.resyncs.append((frozen_sequence, snapshot_version))
        self.calls.append(("emit_resync", frozen_sequence))


def make_cipher(tmp_path: Path) -> EmergencyCipher:
    return EmergencyCipher.open(
        tmp_path / "emergency-keys.json",
        1,
        create_if_missing=True,
    )


def make_store(
    tmp_path: Path,
    cipher: EmergencyCipher | None = None,
) -> EmergencyStore:
    return EmergencyStore(
        tmp_path / "emergency.sqlite",
        cipher or make_cipher(tmp_path),
        writer_id="writer-1",
        min_free_bytes=0,
    )


def fresh_snapshot(now: datetime = NOW) -> FreshnessSnapshot:
    return FreshnessSnapshot(
        auth_at=now,
        policy_at=now,
        settings_at=now,
        secrets_at=now,
    )


def make_coordinator(
    store: EmergencyStore,
    notifier: RecordingNotifier,
) -> EmergencyCoordinator:
    return EmergencyCoordinator(
        failure_threshold=1,
        recovery_threshold=2,
        store=store,
        freshness_provider=lambda: fresh_snapshot(),
        notifier=notifier,
        writer_id="coord-writer",
        clock=lambda: NOW,
    )


def enter_emergency(coordinator: EmergencyCoordinator) -> FenceToken:
    coordinator.record_pg_result(False)
    fence = coordinator.fence
    assert fence is not None
    return fence


def enter_recovering(coordinator: EmergencyCoordinator) -> None:
    coordinator.record_pg_result(True)
    coordinator.record_pg_result(True)
    assert coordinator.mode == "recovering"


def append_upsert(
    journal: EmergencyJournal,
    fence: FenceToken,
    *,
    operation_id: str,
    entity_type: str = "persona",
    entity_id: str = "p-1",
    expected_version: int = 0,
    payload: Mapping[str, object] | None = None,
    now: datetime = NOW,
) -> JournalEntry:
    return journal.append(
        fence=fence,
        operation_id=operation_id,
        entity_type=entity_type,
        entity_id=entity_id,
        payload=payload if payload is not None else {"tone": "kind"},
        expected_version=expected_version,
        now=now,
    )


def journal_entry_count(store: EmergencyStore) -> int:
    with store.read_connection() as conn:
        row = conn.execute("SELECT COUNT(*) FROM journal_entries").fetchone()
    assert row is not None
    return int(row[0])


def test_recovering_mode_freezes_journal_and_clear_requires_recovering(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        fence = enter_emergency(coordinator)
        append_upsert(journal, fence, operation_id="op-1")
        enter_recovering(coordinator)

        entries = journal.entries_through(1)
        assert [entry.sequence for entry in entries] == [1]
        assert entries[0].payload == {"tone": "kind"}

        with pytest.raises(JournalFrozenError):
            append_upsert(
                journal,
                fence,
                operation_id="op-2",
                expected_version=1,
                payload={"tone": "calm"},
            )
        assert store.read_meta()["journal_sequence"] == 1
        assert journal_entry_count(store) == 1

        coordinator.complete_recovery(now=NOW)
        with pytest.raises(EmergencyError):
            journal.clear_through(1)
        assert journal_entry_count(store) == 1
    finally:
        store.close()


@pytest.mark.parametrize("column", ["payload_sha256", "encrypted_payload"])
def test_tampered_journal_entry_fails_with_corruption_detected(
    tmp_path: Path,
    column: str,
) -> None:
    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        projector = SnapshotProjector(store, owner_id="owner-1")
        target = FakeTarget()
        fence = enter_emergency(coordinator)
        append_upsert(journal, fence, operation_id="op-1")
        enter_recovering(coordinator)

        tampered_value: object = "0" * 64 if column == "payload_sha256" else b"tampered"
        with store.write_transaction() as conn:
            conn.execute(
                f"UPDATE journal_entries SET {column} = ? WHERE sequence = 1",
                (tampered_value,),
            )

        replayer = JournalReplayer(
            store,
            journal,
            projector,
            coordinator,
            target,
            clock=lambda: NOW,
        )
        report = replayer.replay()

        assert report.status == "failed"
        assert report.failure_reason == "corruption_detected"
        assert report.checksum_verified is False
        assert report.applied_count == 0
        assert report.snapshot_version is None
        assert journal_entry_count(store) == 1
        assert coordinator.mode == "recovering"
        assert coordinator.normal_write_gate.is_open is False
        assert coordinator.remote_execution_gate.is_held is True
        assert store.read_meta()["mode"] == "recovering"
        assert target.verify_calls == []
        assert target.resyncs == []
        assert coordinator.replay_report is report
        assert any(
            event == "emergency_replay_failed" and reason == "corruption_detected"
            for event, reason, _ in notifier.events
        )
    finally:
        store.close()


def test_tombstones_and_revocations_are_applied_before_upserts(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        projector = SnapshotProjector(store, owner_id="owner-1")
        target = FakeTarget()
        fence = enter_emergency(coordinator)
        append_upsert(journal, fence, operation_id="op-1", entity_id="p-1")
        append_upsert(journal, fence, operation_id="op-2", entity_id="p-2")
        journal.append(
            fence=fence,
            operation_id="op-3",
            entity_type="persona",
            entity_id="p-1",
            action="delete",
            expected_version=1,
            payload={"tombstone": True},
            now=NOW,
        )
        append_upsert(
            journal,
            fence,
            operation_id="op-4",
            entity_type="auth_revocation",
            entity_id="rev-1",
            payload={"revoked": True},
        )
        enter_recovering(coordinator)

        replayer = JournalReplayer(
            store,
            journal,
            projector,
            coordinator,
            target,
            clock=lambda: NOW,
        )
        report = replayer.replay()

        assert report.status == "completed"
        assert report.applied_count == 3
        assert report.tombstone_first_count == 2
        assert report.skipped_tombstoned_count == 1
        assert report.skipped_duplicate_count == 0
        assert [entry.sequence for entry in target.deletes] == [3]
        assert [entry.sequence for entry in target.revocations] == [4]
        assert [entry.sequence for entry in target.upserts] == [2]
        assert [name for name, _ in target.calls] == [
            "stabilize",
            "apply_delete",
            "apply_revocation",
            "apply_upsert",
            "emit_resync",
        ]
        assert target.versions[("persona", "p-1")] == (2, True)
        assert store.read_meta()["mode"] == "normal"
        assert coordinator.mode == "normal"
    finally:
        store.close()


def test_operation_id_dedup_and_completed_receipts_are_never_reexecuted(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        projector = SnapshotProjector(store, owner_id="owner-1")
        target = FakeTarget()
        fence = enter_emergency(coordinator)
        append_upsert(journal, fence, operation_id="op-1")
        journal.append(
            fence=fence,
            operation_id="op-2",
            entity_type="job",
            entity_id="j-1",
            action="ack",
            expected_version=0,
            payload={"acked": True},
            now=NOW,
        )
        journal.append(
            fence=fence,
            operation_id="op-3",
            entity_type="job",
            entity_id="j-2",
            action="receipt",
            expected_version=0,
            payload={"delivered": True},
            now=NOW,
        )
        enter_recovering(coordinator)

        target.applied = {"op-1"}
        target.versions[("persona", "p-1")] = (1, False)
        target.receipt_states = {"op-2": "completed", "op-3": "not_started"}

        replayer = JournalReplayer(
            store,
            journal,
            projector,
            coordinator,
            target,
            clock=lambda: NOW,
        )
        report = replayer.replay()

        assert report.status == "completed"
        assert report.applied_count == 1
        assert report.skipped_duplicate_count == 2
        assert target.upserts == []
        assert [entry.sequence for entry in target.recorded_receipts] == [3]
        assert target.verify_calls == [(1, 3)]
        assert store.read_meta()["mode"] == "normal"
    finally:
        store.close()


def test_unknown_external_effect_blocks_completion(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        projector = SnapshotProjector(store, owner_id="owner-1")
        target = FakeTarget()
        fence = enter_emergency(coordinator)
        journal.append(
            fence=fence,
            operation_id="secret-op-id",
            entity_type="job",
            entity_id="secret-job-id",
            action="ack",
            expected_version=0,
            payload={"acked": True},
            now=NOW,
        )
        enter_recovering(coordinator)
        target.receipt_states = {"secret-op-id": "unknown"}

        replayer = JournalReplayer(
            store,
            journal,
            projector,
            coordinator,
            target,
            clock=lambda: NOW,
        )
        report = replayer.replay()

        assert report.status == "degraded"
        assert report.failure_reason == "unknown_effects"
        assert report.applied_count == 0
        assert report.unknown_effects == (
            UnknownEffect(
                sequence=1,
                operation_id="secret-op-id",
                entity_type="job",
                entity_id="secret-job-id",
                action="ack",
            ),
        )
        assert report.checksum_verified is False
        assert report.snapshot_version is None
        assert target.recorded_receipts == []
        assert target.verify_calls == []
        assert target.resyncs == []
        assert journal_entry_count(store) == 1
        assert coordinator.mode == "recovering"
        assert coordinator.normal_write_gate.is_open is False
        assert coordinator.remote_execution_gate.is_held is True
        assert store.read_meta()["mode"] == "recovering"
        assert coordinator.replay_report is report
        assert coordinator.status().reason == "unknown_effects"
        degraded = [
            (reason, details)
            for event, reason, details in notifier.events
            if event == "emergency_replay_degraded"
        ]
        assert len(degraded) == 1
        reason, details = degraded[0]
        assert reason == "unknown_effects"
        assert details["unknown_effect_count"] == 1
        rendered = repr(details)
        assert "secret-op-id" not in rendered
        assert "secret-job-id" not in rendered
    finally:
        store.close()


def test_version_conflicts_and_tombstoned_upserts_never_overwrite(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        projector = SnapshotProjector(store, owner_id="owner-1")
        target = FakeTarget()
        fence = enter_emergency(coordinator)
        append_upsert(journal, fence, operation_id="op-1", entity_id="p-conflict")
        append_upsert(journal, fence, operation_id="op-2", entity_id="p-tombstoned")
        journal.append(
            fence=fence,
            operation_id="op-3",
            entity_type="persona",
            entity_id="p-ahead",
            action="delete",
            expected_version=0,
            payload={"tombstone": True},
            now=NOW,
        )
        enter_recovering(coordinator)
        target.versions[("persona", "p-conflict")] = (2, False)
        target.versions[("persona", "p-tombstoned")] = (3, True)
        target.versions[("persona", "p-ahead")] = (5, False)

        replayer = JournalReplayer(
            store,
            journal,
            projector,
            coordinator,
            target,
            clock=lambda: NOW,
        )
        report = replayer.replay()

        assert report.status == "degraded"
        assert report.failure_reason == "conflicts_detected"
        assert report.applied_count == 0
        assert target.upserts == []
        assert target.deletes == []
        assert target.versions[("persona", "p-conflict")] == (2, False)
        assert target.versions[("persona", "p-tombstoned")] == (3, True)
        assert target.versions[("persona", "p-ahead")] == (5, False)
        reasons = {
            (conflict.entity_id, conflict.reason) for conflict in report.conflicts
        }
        assert reasons == {
            ("p-conflict", "version_mismatch"),
            ("p-tombstoned", "tombstoned"),
            ("p-ahead", "version_ahead"),
        }
        assert all(isinstance(c, ReplayConflict) for c in report.conflicts)
        assert target.verify_calls == []
        assert target.resyncs == []
        assert journal_entry_count(store) == 3
        assert coordinator.mode == "recovering"
        assert coordinator.normal_write_gate.is_open is False
        assert coordinator.remote_execution_gate.is_held is True
        assert store.read_meta()["mode"] == "recovering"
        assert coordinator.status().reason == "conflicts_detected"
    finally:
        store.close()


def test_happy_path_verifies_rebuilds_resyncs_clears_and_returns_to_normal(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        projector = SnapshotProjector(store, owner_id="owner-1")
        target = FakeTarget()
        fence = enter_emergency(coordinator)
        append_upsert(journal, fence, operation_id="op-1", entity_id="p-1")
        journal.append(
            fence=fence,
            operation_id="op-2",
            entity_type="persona",
            entity_id="p-2",
            action="delete",
            expected_version=0,
            payload={"tombstone": True},
            now=NOW,
        )
        journal.append(
            fence=fence,
            operation_id="op-3",
            entity_type="job",
            entity_id="j-1",
            action="receipt",
            expected_version=0,
            payload={"delivered": True},
            now=NOW,
        )
        enter_recovering(coordinator)
        target.snapshot = [
            SnapshotEntity(
                entity_type="persona",
                entity_id="p-1",
                payload={"tone": "kind"},
                entity_version=2,
            )
        ]

        replayer = JournalReplayer(
            store,
            journal,
            projector,
            coordinator,
            target,
            clock=lambda: NOW,
        )
        report = replayer.replay()

        assert report.status == "completed"
        assert report.frozen_sequence == 3
        assert report.applied_count == 3
        assert report.skipped_duplicate_count == 0
        assert report.tombstone_first_count == 1
        assert report.skipped_tombstoned_count == 0
        assert report.conflicts == ()
        assert report.unknown_effects == ()
        assert report.checksum_verified is True
        assert report.failure_reason is None
        assert report.verification_errors == ()
        assert report.snapshot_version == 1
        assert report.started_at == NOW
        assert report.completed_at == NOW
        assert target.verify_calls == [(3, 3)]
        assert target.resyncs == [(3, 1)]
        assert journal_entry_count(store) == 0
        with store.read_connection() as conn:
            outbox_row = conn.execute(
                "SELECT COUNT(*) FROM emergency_outbox"
            ).fetchone()
        assert outbox_row == (0,)
        meta = store.read_meta()
        assert meta["mode"] == "normal"
        assert meta["journal_sequence"] == 3
        assert meta["last_sync_at"] == to_iso(NOW)
        assert coordinator.mode == "normal"
        assert coordinator.normal_write_gate.is_open is True
        assert coordinator.remote_execution_gate.is_open is True
        assert coordinator.replay_report is report
        records = projector.load_snapshot()
        assert len(records) == 1
        assert records[0].snapshot_version == 1
        assert records[0].entity_id == "p-1"
        completed_events = [
            (reason, details)
            for event, reason, details in notifier.events
            if event == "emergency_replay_completed"
        ]
        assert len(completed_events) == 1
        reason, details = completed_events[0]
        assert reason == "replay_complete"
        assert details["applied_count"] == 3
        assert details["snapshot_version"] == 1
        assert details["frozen_sequence"] == 3
    finally:
        store.close()


def test_replay_measures_exact_rpo_rto_and_loss_window(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        projector = SnapshotProjector(store, owner_id="owner-1")
        target = FakeTarget()
        fence = enter_emergency(coordinator)
        append_upsert(
            journal,
            fence,
            operation_id="op-1",
            now=NOW + timedelta(seconds=60),
        )
        enter_recovering(coordinator)
        store.update_meta(last_sync_at=to_iso(NOW))

        clock = SequenceClock(
            NOW + timedelta(seconds=120),
            NOW + timedelta(seconds=150),
        )
        replayer = JournalReplayer(
            store,
            journal,
            projector,
            coordinator,
            target,
            clock=clock,
        )
        report = replayer.replay()

        assert report.status == "completed"
        assert report.measured_rpo_seconds == 60.0
        assert report.loss_window_seconds == 120.0
        assert report.measured_rto_seconds == 30.0
        assert report.started_at == NOW + timedelta(seconds=120)
        assert report.completed_at == NOW + timedelta(seconds=150)
        assert store.read_meta()["last_sync_at"] == to_iso(NOW + timedelta(seconds=150))
    finally:
        store.close()


@pytest.mark.parametrize(
    ("scenario", "expected_status", "expected_reason", "journal_preserved"),
    [
        ("stabilize", "failed", "stabilization_failed", True),
        ("applied_operations", "failed", "target_state_unavailable", True),
        ("apply", "failed", "apply_failed", True),
        ("verify_raise", "degraded", "verification_failed", True),
        ("verify_not_ok", "degraded", "verification_failed", True),
        ("verify_checksum", "degraded", "verification_failed", True),
        ("snapshot_entities", "failed", "snapshot_rebuild_failed", True),
        ("resync", "failed", "resync_failed", True),
        ("clear", "failed", "journal_clear_failed", True),
        ("complete", "failed", "completion_failed", False),
    ],
)
def test_replay_failures_preserve_journal_and_closed_gates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    expected_status: ReplayStatus,
    expected_reason: str,
    journal_preserved: bool,
) -> None:
    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        projector = SnapshotProjector(store, owner_id="owner-1")
        target = FakeTarget()
        fence = enter_emergency(coordinator)
        append_upsert(journal, fence, operation_id="op-1")
        enter_recovering(coordinator)

        if scenario == "stabilize":
            target.stabilize_error = EmergencyError("stabilize")
        elif scenario == "applied_operations":
            target.applied_operations_error = RuntimeError("target unavailable")
        elif scenario == "apply":
            target.apply_error = EmergencyError("apply")
        elif scenario == "verify_raise":
            target.verify_error = EmergencyError("verify")
        elif scenario == "verify_not_ok":
            target.verification = ReplayVerification(
                ok=False,
                checksum_verified=True,
                violations=("count_mismatch",),
            )
        elif scenario == "verify_checksum":
            target.verification = ReplayVerification(ok=True, checksum_verified=False)
        elif scenario == "snapshot_entities":
            target.snapshot_entities_error = EmergencyError("snapshot")
        elif scenario == "resync":
            target.resync_error = EmergencyError("resync")
        elif scenario == "clear":

            def fail_clear(sequence: int) -> int:
                del sequence
                raise EmergencyError("clear failed")

            monkeypatch.setattr(journal, "clear_through", fail_clear)
        elif scenario == "complete":

            def fail_complete(now: datetime | None = None) -> EmergencyStatus:
                del now
                raise EmergencyError("complete failed")

            monkeypatch.setattr(coordinator, "complete_recovery", fail_complete)

        replayer = JournalReplayer(
            store,
            journal,
            projector,
            coordinator,
            target,
            clock=lambda: NOW,
        )
        report = replayer.replay()

        assert report.status == expected_status
        assert report.failure_reason == expected_reason
        assert report.snapshot_version is None
        assert coordinator.mode == "recovering"
        assert coordinator.normal_write_gate.is_open is False
        assert coordinator.remote_execution_gate.is_held is True
        assert store.read_meta()["mode"] == "recovering"
        assert coordinator.replay_report is report
        assert coordinator.status().reason == expected_reason
        assert journal_entry_count(store) == (1 if journal_preserved else 0)
        event_name = (
            "emergency_replay_failed"
            if expected_status == "failed"
            else "emergency_replay_degraded"
        )
        assert any(
            event == event_name and reason == expected_reason
            for event, reason, _ in notifier.events
        )
        if scenario == "verify_not_ok":
            assert report.verification_errors == ("count_mismatch",)
            assert report.checksum_verified is True
        if scenario == "verify_checksum":
            assert report.checksum_verified is False
    finally:
        store.close()


def test_resume_persisted_recovery_keeps_gates_closed_after_restart(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        fence = enter_emergency(coordinator)
        append_upsert(journal, fence, operation_id="op-1")
        enter_recovering(coordinator)
        assert store.read_meta()["mode"] == "recovering"

        restarted_notifier = RecordingNotifier()
        restarted = make_coordinator(store, restarted_notifier)
        assert restarted.mode == "normal"
        status = restarted.resume_persisted_recovery()

        assert status.mode == "recovering"
        assert status.banner == "read_only"
        assert status.writable is False
        assert restarted.mode == "recovering"
        assert restarted.normal_write_gate.is_open is False
        assert restarted.remote_execution_gate.is_held is True
        assert store.read_meta()["mode"] == "recovering"
        assert any(
            event == "emergency_recovering" and reason == "journal_replay_pending"
            for event, reason, _ in restarted_notifier.events
        )
    finally:
        store.close()


def test_resume_persisted_recovery_treats_emergency_with_pending_journal_as_recovering(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        fence = enter_emergency(coordinator)
        append_upsert(journal, fence, operation_id="op-1")
        assert store.read_meta()["mode"] == "emergency"
        assert store.read_meta()["journal_sequence"] == 1

        restarted = make_coordinator(store, RecordingNotifier())
        status = restarted.resume_persisted_recovery()

        assert status.mode == "recovering"
        assert restarted.mode == "recovering"
        assert restarted.normal_write_gate.is_open is False
        assert restarted.remote_execution_gate.is_held is True
        assert store.read_meta()["mode"] == "recovering"
    finally:
        store.close()


def test_resume_persisted_recovery_keeps_persisted_blocked_mode(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        coordinator.fail_closed("stale_state")
        assert store.read_meta()["mode"] == "blocked"

        restarted_notifier = RecordingNotifier()
        restarted = make_coordinator(store, restarted_notifier)
        status = restarted.resume_persisted_recovery()

        assert status.mode == "blocked"
        assert status.banner == "read_only"
        assert status.writable is False
        assert status.reason == "persisted_blocked"
        assert restarted.mode == "blocked"
        assert restarted.normal_write_gate.is_open is False
        assert restarted.remote_execution_gate.is_open is False
        assert restarted.remote_execution_gate.is_held is True
        assert store.read_meta()["mode"] == "blocked"
        assert any(
            event == "emergency_recovery_blocked" and reason == "persisted_blocked"
            for event, reason, _ in restarted_notifier.events
        )
    finally:
        store.close()


def test_resume_persisted_recovery_stays_normal_without_pending_journal(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        status = coordinator.resume_persisted_recovery()

        assert status.mode == "normal"
        assert status.writable is True
        assert coordinator.mode == "normal"
        assert coordinator.normal_write_gate.is_open is True
        assert coordinator.remote_execution_gate.is_open is True
        assert store.read_meta()["mode"] == "normal"
    finally:
        store.close()


def test_replay_empty_archived_window_completes_without_entries(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        projector = SnapshotProjector(store, owner_id="owner-1")
        target = FakeTarget()
        enter_emergency(coordinator)
        store.update_meta(journal_sequence=4)
        enter_recovering(coordinator)

        replayer = JournalReplayer(
            store,
            journal,
            projector,
            coordinator,
            target,
            clock=lambda: NOW,
        )
        report = replayer.replay()

        assert report.status == "completed"
        assert report.frozen_sequence == 4
        assert report.applied_count == 0
        assert report.skipped_duplicate_count == 0
        assert report.tombstone_first_count == 0
        assert target.verify_calls == [(0, 4)]
        assert report.snapshot_version == 1
        assert target.resyncs == [(4, 1)]
        assert journal_entry_count(store) == 0
        meta = store.read_meta()
        assert meta["mode"] == "normal"
        assert meta["journal_sequence"] == 4
        assert coordinator.mode == "normal"
    finally:
        store.close()


def test_replay_completed_notification_contains_only_scalar_counts(
    tmp_path: Path,
) -> None:
    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        projector = SnapshotProjector(store, owner_id="owner-1")
        target = FakeTarget()
        fence = enter_emergency(coordinator)
        append_upsert(
            journal,
            fence,
            operation_id="secret-op-id",
            entity_id="secret-entity-id",
            payload={
                "token": "SECRET_TOKEN",
                "api_key": "SECRET_KEY",
                "note": "private-note",
            },
        )
        enter_recovering(coordinator)

        replayer = JournalReplayer(
            store,
            journal,
            projector,
            coordinator,
            target,
            clock=lambda: NOW,
        )
        report = replayer.replay()

        assert report.status == "completed"
        completed = [
            (reason, details)
            for event, reason, details in notifier.events
            if event == "emergency_replay_completed"
        ]
        assert len(completed) == 1
        reason, details = completed[0]
        assert reason == "replay_complete"
        assert details["applied_count"] == 1
        for value in details.values():
            assert isinstance(value, (str, int, float, bool))
        rendered = repr(details)
        for secret in (
            "secret-op-id",
            "secret-entity-id",
            "SECRET_TOKEN",
            "SECRET_KEY",
            "private-note",
        ):
            assert secret not in rendered
    finally:
        store.close()


def test_replay_requires_recovering_mode(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        projector = SnapshotProjector(store, owner_id="owner-1")
        target = FakeTarget()
        replayer = JournalReplayer(
            store,
            journal,
            projector,
            coordinator,
            target,
            clock=lambda: NOW,
        )
        with pytest.raises(EmergencyError):
            replayer.replay()
        assert target.calls == []
    finally:
        store.close()


class RaisingNotifier:
    def notify(
        self,
        event: str,
        *,
        reason: str,
        details: Mapping[str, object] | None = None,
    ) -> None:
        del event, reason, details
        raise RuntimeError("notifier failed")


def test_resume_persisted_recovery_blocks_when_store_factory_fails() -> None:
    def failing_factory() -> EmergencyStore:
        raise CorruptionDetected("corrupt store")

    notifier = RecordingNotifier()
    coordinator = EmergencyCoordinator(
        failure_threshold=1,
        store_factory=failing_factory,
        notifier=notifier,
        clock=lambda: NOW,
    )

    status = coordinator.resume_persisted_recovery()

    assert status.mode == "blocked"
    assert coordinator.mode == "blocked"
    assert coordinator.normal_write_gate.is_open is False
    assert coordinator.remote_execution_gate.is_open is False
    assert status.writable is False
    assert status.reason == "corruption_detected"
    assert any(
        event == "emergency_recovery_blocked" and reason == "corruption_detected"
        for event, reason, _ in notifier.events
    )


def test_resume_persisted_recovery_blocks_when_read_meta_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = make_store(tmp_path)

    def failing_read_meta() -> dict[str, Any]:
        raise KeyMismatchError("key mismatch")

    monkeypatch.setattr(store, "read_meta", failing_read_meta)
    notifier = RecordingNotifier()
    coordinator = EmergencyCoordinator(
        failure_threshold=1,
        store_factory=lambda: store,
        notifier=notifier,
        clock=lambda: NOW,
    )

    status = coordinator.resume_persisted_recovery()

    assert status.mode == "blocked"
    assert coordinator.mode == "blocked"
    assert coordinator.normal_write_gate.is_open is False
    assert coordinator.remote_execution_gate.is_open is False
    assert status.writable is False
    assert status.reason == "key_mismatch"
    assert any(
        event == "emergency_recovery_blocked" and reason == "key_mismatch"
        for event, reason, _ in notifier.events
    )


def test_resume_persisted_recovery_survives_notifier_failure() -> None:
    def failing_factory() -> EmergencyStore:
        raise RuntimeError("store unavailable")

    coordinator = EmergencyCoordinator(
        failure_threshold=1,
        store_factory=failing_factory,
        notifier=RaisingNotifier(),
        clock=lambda: NOW,
    )

    status = coordinator.resume_persisted_recovery()

    assert status.mode == "blocked"
    assert coordinator.normal_write_gate.is_open is False
    assert coordinator.remote_execution_gate.is_open is False
    assert status.reason == "ownership_unknown"


def test_postgres_replay_target_replays_against_real_postgres(
    tmp_path: Path,
    postgres_dsn: str,
) -> None:
    async def setup() -> UUID:
        await apply_migrations(postgres_dsn)
        engine = create_null_pool_engine(
            postgres_dsn,
            timeout=3.0,
            command_timeout=30.0,
        )
        try:
            owner_id = uuid4()
            async with engine.begin() as connection:
                await connection.execute(insert(owner).values(id=owner_id))
            return owner_id
        finally:
            await engine.dispose()

    owner_id = asyncio.run(setup())

    async def seed_completed_receipt(operation_id: str) -> None:
        engine = create_null_pool_engine(
            postgres_dsn,
            timeout=3.0,
            command_timeout=30.0,
        )
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    insert(outbox).values(
                        event_id=uuid4(),
                        owner_id=owner_id,
                        topic="emergency.replay.receipt",
                        entity_type="emergency_replay",
                        entity_id=uuid4(),
                        payload={
                            "operation_id": operation_id,
                            "status": "completed",
                        },
                        schema_version=1,
                        trace_id=uuid4(),
                    )
                )
        finally:
            await engine.dispose()

    asyncio.run(seed_completed_receipt("op-ack-completed"))

    async def read_outbox() -> list[tuple[str, dict[str, Any]]]:
        engine = create_null_pool_engine(
            postgres_dsn,
            timeout=3.0,
            command_timeout=30.0,
        )
        try:
            async with engine.connect() as connection:
                result = await connection.execute(
                    select(outbox.c.topic, outbox.c.payload)
                    .where(outbox.c.owner_id == owner_id)
                    .order_by(outbox.c.created_at, outbox.c.event_id)
                )
                return [
                    (str(row["topic"]), dict(row["payload"]))
                    for row in result.mappings().all()
                    if isinstance(row["payload"], Mapping)
                ]
        finally:
            await engine.dispose()

    store = make_store(tmp_path)
    notifier = RecordingNotifier()
    try:
        coordinator = make_coordinator(store, notifier)
        journal = EmergencyJournal(store, owner_id="owner-1")
        projector = SnapshotProjector(store, owner_id="owner-1")

        def failing_redis_check() -> None:
            raise RuntimeError("redis unavailable")

        target = PostgresReplayTarget(
            postgres_dsn,
            owner_id=owner_id,
            redis_check=failing_redis_check,
            clock=lambda: NOW,
        )
        fence = enter_emergency(coordinator)
        append_upsert(
            journal,
            fence,
            operation_id="op-upsert",
            payload={
                "tone": "kind",
                "note": "private-note",
                "api_key": "SECRET_KEY",
                "token": "SECRET_TOKEN",
            },
        )
        journal.append(
            fence=fence,
            operation_id="op-delete",
            entity_type="persona",
            entity_id="p-2",
            action="delete",
            expected_version=0,
            payload={"tombstone": True},
            now=NOW,
        )
        journal.append(
            fence=fence,
            operation_id="op-revoke",
            entity_type="auth_revocation",
            entity_id="rev-1",
            expected_version=0,
            payload={"revoked": True},
            now=NOW,
        )
        journal.append(
            fence=fence,
            operation_id="op-receipt",
            entity_type="job",
            entity_id="j-1",
            action="receipt",
            expected_version=0,
            payload={"delivered": True},
            now=NOW,
        )
        journal.append(
            fence=fence,
            operation_id="op-ack-completed",
            entity_type="job",
            entity_id="j-2",
            action="ack",
            expected_version=0,
            payload={"acked": True},
            now=NOW,
        )
        enter_recovering(coordinator)

        replayer = JournalReplayer(
            store,
            journal,
            projector,
            coordinator,
            target,
            clock=lambda: NOW,
        )
        report = replayer.replay()

        assert report.status == "completed"
        assert report.frozen_sequence == 5
        assert report.applied_count == 4
        assert report.skipped_duplicate_count == 1
        assert report.tombstone_first_count == 2
        assert report.checksum_verified is True
        assert report.failure_reason is None
        assert report.snapshot_version == 1
        assert coordinator.mode == "normal"
        assert coordinator.normal_write_gate.is_open is True
        assert coordinator.remote_execution_gate.is_open is True
        assert store.read_meta()["mode"] == "normal"
        assert journal_entry_count(store) == 0
        records = projector.load_snapshot()
        assert [(record.entity_type, record.entity_id) for record in records] == [
            ("persona", "p-1")
        ]
        assert records[0].payload == {"tone": "kind", "note": "private-note"}
        assert target.applied_operations() == frozenset({"op-upsert"})
        assert target.get_version("persona", "p-1") == (1, False)
        assert target.get_version("persona", "p-2") == (1, True)
        assert target.get_version("auth_revocation", "rev-1") == (1, True)

        rows = asyncio.run(read_outbox())
        topics = [topic for topic, _ in rows]
        assert topics.count("emergency.replay.applied") == 1
        assert topics.count("emergency.replay.delete") == 1
        assert topics.count("emergency.replay.revocation") == 1
        assert topics.count("emergency.replay.receipt") == 2
        assert topics.count("emergency.resync") == 1
        resync_payload = next(
            payload for topic, payload in rows if topic == "emergency.resync"
        )
        assert resync_payload["frozen_sequence"] == 5
        assert resync_payload["snapshot_version"] == 1
        recorded_receipts = [
            payload
            for topic, payload in rows
            if topic == "emergency.replay.receipt"
            and payload.get("operation_id") == "op-receipt"
        ]
        assert len(recorded_receipts) == 1
        assert recorded_receipts[0]["status"] == "recorded"
        completed_receipts = [
            payload
            for topic, payload in rows
            if topic == "emergency.replay.receipt"
            and payload.get("operation_id") == "op-ack-completed"
        ]
        assert len(completed_receipts) == 1
        assert completed_receipts[0]["status"] == "completed"
        applied_payload = next(
            payload for topic, payload in rows if topic == "emergency.replay.applied"
        )
        assert applied_payload["data"] == {
            "tone": "kind",
            "note": "private-note",
        }
        assert set(applied_payload["data"]) == {"tone", "note"}
        rendered_rows = repr(rows)
        for secret in ("SECRET_KEY", "SECRET_TOKEN", "api_key", "token"):
            assert secret not in rendered_rows
        for topic, payload in rows:
            if topic == "emergency.replay.applied":
                continue
            assert "data" not in payload
            assert set(payload).isdisjoint({"tone", "delivered", "acked", "revoked"})
            assert set(payload.values()).isdisjoint(
                {"kind", "delivered", "acked", "revoked"}
            )
    finally:
        store.close()
