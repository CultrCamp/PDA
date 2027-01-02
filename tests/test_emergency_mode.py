"""Emergency mode coordination, gates and freshness tests (Issue #37)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from pda_persistence.emergency import (
    CorruptionDetected,
    EmergencyCipher,
    EmergencyCoordinator,
    EmergencyError,
    EmergencyReadOnlyError,
    EmergencyStatus,
    EmergencyStore,
    FreshnessGuard,
    FreshnessSnapshot,
    KeyMismatchError,
    LowDiskError,
    NormalWriteGate,
    PermissionDeniedError,
    RemoteExecutionGate,
    RemoteExecutionHeldError,
    SchemaMismatchError,
    SnapshotEntity,
    SnapshotProjector,
    StructuredLogNotifier,
    UnsafeFilesystemError,
)

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)


class RecordingNotifier:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    def notify(
        self,
        event: str,
        *,
        reason: str,
        details: Mapping[str, object] | None = None,
    ) -> None:
        del details
        self.events.append((event, reason))


def fresh_snapshot(now: datetime = NOW) -> FreshnessSnapshot:
    return FreshnessSnapshot(
        auth_at=now,
        policy_at=now,
        settings_at=now,
        secrets_at=now,
    )


def make_cipher(tmp_path: Path) -> EmergencyCipher:
    return EmergencyCipher.open(
        tmp_path / "emergency-keys.json",
        1,
        create_if_missing=True,
    )


def make_store(tmp_path: Path, cipher: EmergencyCipher) -> EmergencyStore:
    return EmergencyStore(
        tmp_path / "emergency.sqlite",
        cipher,
        writer_id="writer-1",
        min_free_bytes=0,
    )


def test_normal_write_gate_tracks_in_flight_writes_for_quiesce() -> None:
    gate = NormalWriteGate()
    assert gate.is_open is True
    assert gate.in_flight == 0
    gate.ensure_open()
    with gate.write():
        assert gate.in_flight == 1
        gate.close()
        assert gate.is_open is False
        with pytest.raises(EmergencyReadOnlyError):
            gate.ensure_open()
        with pytest.raises(EmergencyReadOnlyError), gate.write():
            pass
        assert gate.wait_quiesced(0.02) is False
    assert gate.in_flight == 0
    assert gate.wait_quiesced(0.5) is True
    gate.open()
    gate.ensure_open()


def test_remote_execution_gate_hold_and_release() -> None:
    gate = RemoteExecutionGate()
    assert gate.is_open is True
    assert gate.is_held is False
    gate.ensure_open()
    gate.hold()
    assert gate.is_held is True
    with pytest.raises(RemoteExecutionHeldError):
        gate.ensure_open()
    gate.release()
    gate.ensure_open()


def test_freshness_guard_checks_ages_and_revocation() -> None:
    guard = FreshnessGuard(
        max_auth_age=timedelta(minutes=5),
        max_policy_age=timedelta(minutes=10),
        max_settings_age=timedelta(minutes=15),
        max_secrets_age=timedelta(minutes=20),
    )
    fresh = guard.check(fresh_snapshot(), now=NOW)
    assert fresh.ok is True
    assert fresh.reason is None
    assert fresh.auth_fresh is True

    stale_auth = guard.check(
        FreshnessSnapshot(
            auth_at=NOW - timedelta(minutes=6),
            policy_at=NOW,
            settings_at=NOW,
            secrets_at=NOW,
        ),
        now=NOW,
    )
    assert stale_auth.ok is False
    assert stale_auth.auth_fresh is False
    assert stale_auth.reason == "stale_auth"

    missing = guard.check(FreshnessSnapshot(), now=NOW)
    assert missing.ok is False
    assert missing.reason == "stale_auth"
    assert missing.policy_fresh is False
    assert missing.settings_fresh is False
    assert missing.secrets_fresh is False

    future = guard.check(
        FreshnessSnapshot(
            auth_at=NOW + timedelta(minutes=1),
            policy_at=NOW,
            settings_at=NOW,
            secrets_at=NOW,
        ),
        now=NOW,
    )
    assert future.auth_fresh is False

    revoked = guard.check(
        FreshnessSnapshot(
            auth_at=NOW,
            policy_at=NOW,
            settings_at=NOW,
            secrets_at=NOW,
            revoked=True,
        ),
        now=NOW,
    )
    assert revoked.ok is False
    assert revoked.reason == "revoked"

    with pytest.raises(ValueError):
        FreshnessGuard(max_auth_age=timedelta(0))


def test_structured_log_notifier_redacts_sensitive_details(
    caplog: pytest.LogCaptureFixture,
) -> None:
    notifier = StructuredLogNotifier()
    with caplog.at_level(logging.WARNING, logger="pda_persistence.emergency"):
        notifier.notify(
            "emergency_entered",
            reason="postgres_unavailable",
            details={
                "owner_epoch": 1,
                "writer_id": "writer-1",
                "api_key": "SECRET_API_KEY",
                "secret_value": "SECRET_VALUE",
                "raw_secret": "SECRET_RAW",
            },
        )
    assert "emergency_event=emergency_entered" in caplog.text
    assert "reason=postgres_unavailable" in caplog.text
    assert "owner_epoch" in caplog.text
    assert "SECRET_API_KEY" not in caplog.text
    assert "SECRET_VALUE" not in caplog.text
    assert "SECRET_RAW" not in caplog.text


def test_coordinator_stays_normal_below_threshold_and_ignores_redis() -> None:
    def factory() -> EmergencyStore:
        raise AssertionError("store must not be opened below threshold")

    coordinator = EmergencyCoordinator(
        failure_threshold=3,
        store_factory=factory,
        clock=lambda: NOW,
    )
    status = coordinator.status()
    assert status.mode == "normal"
    assert status.banner is None
    assert status.writable is True
    assert status.journal_available is False
    assert status.reason is None

    coordinator.record_pg_result(False)
    coordinator.record_pg_result(False)
    assert coordinator.mode == "normal"
    coordinator.record_pg_result(True)
    coordinator.record_pg_result(False)
    coordinator.record_pg_result(False)
    assert coordinator.mode == "normal"

    for _ in range(10):
        coordinator.record_redis_result(False)
    assert coordinator.mode == "normal"
    assert coordinator.normal_write_gate.is_open is True
    assert coordinator.remote_execution_gate.is_held is False


def test_coordinator_claims_epoch_and_enters_writable_emergency(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    notifier = RecordingNotifier()
    coordinator = EmergencyCoordinator(
        failure_threshold=3,
        store_factory=lambda: EmergencyStore(
            tmp_path / "emergency.sqlite",
            cipher,
            writer_id="coord-writer",
            min_free_bytes=0,
        ),
        freshness_provider=lambda: fresh_snapshot(),
        notifier=notifier,
        writer_id="coord-writer",
        clock=lambda: NOW,
    )
    try:
        coordinator.record_pg_result(False)
        coordinator.record_pg_result(False)
        coordinator.record_pg_result(False)
        status = coordinator.status()
        assert status.mode == "emergency"
        assert status.banner == "emergency"
        assert status.writable is True
        assert status.journal_available is True
        assert status.owner_epoch == 1
        assert status.journal_sequence == 0
        assert status.snapshot_version == 0
        assert status.snapshot_at is None
        assert status.auth_fresh is True
        assert status.policy_fresh is True
        assert status.settings_fresh is True
        assert status.secrets_fresh is True
        assert status.reason == "postgres_unavailable"
        assert coordinator.journal_available is True
        assert coordinator.normal_write_gate.is_open is False
        assert coordinator.remote_execution_gate.is_open is True
        assert ("emergency_entered", "postgres_unavailable") in notifier.events

        store = coordinator.store
        assert store is not None
        meta = store.read_meta()
        assert meta["mode"] == "emergency"
        assert meta["owner_epoch"] == 1
        assert meta["writer_id"] == "coord-writer"

        projector = SnapshotProjector(store)
        projector.rebuild(
            [
                SnapshotEntity(
                    entity_type="persona",
                    entity_id="p-1",
                    payload={"tone": "kind"},
                )
            ],
            now=NOW,
        )
        refreshed = coordinator.refresh()
        assert refreshed.mode == "emergency"
        assert refreshed.snapshot_version == 1
        assert refreshed.snapshot_at == NOW
    finally:
        store = coordinator.store
        if store is not None:
            store.close()


def test_coordinator_fails_closed_when_freshness_metadata_is_missing(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    notifier = RecordingNotifier()
    try:
        coordinator = EmergencyCoordinator(
            failure_threshold=1,
            store=store,
            notifier=notifier,
            writer_id="coord-writer",
            clock=lambda: NOW,
        )
        coordinator.record_pg_result(False)
        status = coordinator.status()
        assert status.mode == "blocked"
        assert status.banner == "read_only"
        assert status.writable is False
        assert status.journal_available is False
        assert status.reason == "stale_auth"
        assert status.auth_fresh is False
        assert status.policy_fresh is False
        assert status.settings_fresh is False
        assert status.secrets_fresh is False
        assert ("emergency_blocked", "stale_auth") in notifier.events
        meta = store.read_meta()
        assert meta["mode"] == "blocked"
        assert meta["owner_epoch"] == 0
    finally:
        store.close()


def test_coordinator_uses_store_freshness_metadata_when_no_provider(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    store.update_meta(
        auth_checked_at=NOW.isoformat(),
        policy_checked_at=NOW.isoformat(),
        settings_checked_at=NOW.isoformat(),
        secret_checked_at=NOW.isoformat(),
    )
    notifier = RecordingNotifier()
    try:
        coordinator = EmergencyCoordinator(
            failure_threshold=1,
            store=store,
            notifier=notifier,
            writer_id="coord-writer",
            clock=lambda: NOW,
        )
        coordinator.record_pg_result(False)
        status = coordinator.status()
        assert status.mode == "emergency"
        assert status.banner == "emergency"
        assert status.writable is True
        assert status.auth_fresh is True
        assert status.policy_fresh is True
        assert status.settings_fresh is True
        assert status.secrets_fresh is True
        assert status.owner_epoch == 1
        assert ("emergency_entered", "postgres_unavailable") in notifier.events
    finally:
        store.close()


def test_coordinator_falls_back_to_read_only_when_quiesce_times_out(
    tmp_path: Path,
) -> None:
    notifier = RecordingNotifier()
    factory_calls = 0

    def factory() -> EmergencyStore:
        nonlocal factory_calls
        factory_calls += 1
        return make_store(tmp_path, make_cipher(tmp_path))

    coordinator = EmergencyCoordinator(
        failure_threshold=1,
        recovery_threshold=2,
        quiesce_timeout=0.05,
        store_factory=factory,
        notifier=notifier,
        clock=lambda: NOW,
    )
    with coordinator.normal_write_gate.write():
        coordinator.record_pg_result(False)
        status = coordinator.status()
        assert status.mode == "read_only"
        assert status.banner == "read_only"
        assert status.writable is False
        assert status.journal_available is False
        assert status.reason == "quiesce_timeout"
    assert factory_calls == 0
    assert ("emergency_read_only", "quiesce_timeout") in notifier.events
    assert coordinator.remote_execution_gate.is_held is True
    with pytest.raises(RemoteExecutionHeldError):
        coordinator.remote_execution_gate.ensure_open()
    with pytest.raises(EmergencyReadOnlyError):
        coordinator.normal_write_gate.ensure_open()

    for _ in range(2):
        coordinator.record_pg_result(True)
    recovered = coordinator.status()
    assert recovered.mode == "normal"
    assert recovered.banner is None
    assert recovered.writable is True
    assert recovered.reason is None
    assert coordinator.normal_write_gate.is_open is True
    assert coordinator.remote_execution_gate.is_open is True
    assert ("emergency_recovered", "postgres_recovered") in notifier.events


def test_coordinator_falls_back_to_read_only_when_ownership_is_unknown(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    owner_store = make_store(tmp_path, cipher)
    notifier = RecordingNotifier()
    try:
        coordinator = EmergencyCoordinator(
            failure_threshold=1,
            recovery_threshold=2,
            store_factory=lambda: EmergencyStore(
                tmp_path / "emergency.sqlite",
                cipher,
                writer_id="coord-writer",
                min_free_bytes=0,
            ),
            notifier=notifier,
            clock=lambda: NOW,
        )
        coordinator.record_pg_result(False)
        status = coordinator.status()
        assert status.mode == "read_only"
        assert status.banner == "read_only"
        assert status.writable is False
        assert status.journal_available is False
        assert status.reason == "ownership_unknown"
        assert ("emergency_read_only", "ownership_unknown") in notifier.events
        assert coordinator.remote_execution_gate.is_held is True

        for _ in range(2):
            coordinator.record_pg_result(True)
        recovered = coordinator.status()
        assert recovered.mode == "normal"
        assert recovered.banner is None
        assert recovered.writable is True
        assert recovered.reason is None
        assert coordinator.normal_write_gate.is_open is True
        assert coordinator.remote_execution_gate.is_open is True
        assert ("emergency_recovered", "postgres_recovered") in notifier.events
    finally:
        owner_store.close()


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (LowDiskError("low disk"), "low_disk"),
        (SchemaMismatchError("schema"), "schema_mismatch"),
        (KeyMismatchError("key"), "key_mismatch"),
        (CorruptionDetected("corrupt"), "corruption_detected"),
        (UnsafeFilesystemError("filesystem"), "unsafe_filesystem"),
        (PermissionDeniedError("permission"), "permission_denied"),
        (EmergencyError("store"), "store_error"),
        (RuntimeError("unexpected"), "store_validation_failed"),
    ],
)
def test_coordinator_blocks_when_store_validation_fails(
    error: Exception,
    reason: str,
) -> None:
    def factory() -> EmergencyStore:
        raise error

    notifier = RecordingNotifier()
    coordinator = EmergencyCoordinator(
        failure_threshold=1,
        store_factory=factory,
        notifier=notifier,
        clock=lambda: NOW,
    )
    coordinator.record_pg_result(False)
    status = coordinator.status()
    assert status.mode == "blocked"
    assert status.banner == "read_only"
    assert status.writable is False
    assert status.journal_available is False
    assert status.reason == reason
    assert ("emergency_blocked", reason) in notifier.events
    assert coordinator.normal_write_gate.is_open is False
    assert coordinator.remote_execution_gate.is_held is True


@pytest.mark.parametrize(
    ("snapshot", "reason"),
    [
        (
            FreshnessSnapshot(
                auth_at=NOW - timedelta(hours=1),
                policy_at=NOW,
                settings_at=NOW,
                secrets_at=NOW,
            ),
            "stale_auth",
        ),
        (
            FreshnessSnapshot(
                auth_at=NOW,
                policy_at=NOW - timedelta(hours=1),
                settings_at=NOW,
                secrets_at=NOW,
            ),
            "stale_policy",
        ),
        (
            FreshnessSnapshot(
                auth_at=NOW,
                policy_at=NOW,
                settings_at=NOW - timedelta(hours=1),
                secrets_at=NOW,
            ),
            "stale_settings",
        ),
        (
            FreshnessSnapshot(
                auth_at=NOW,
                policy_at=NOW,
                settings_at=NOW,
                secrets_at=NOW - timedelta(hours=1),
            ),
            "stale_secrets",
        ),
        (
            FreshnessSnapshot(
                auth_at=NOW,
                policy_at=NOW,
                settings_at=NOW,
                secrets_at=NOW,
                revoked=True,
            ),
            "revoked",
        ),
    ],
)
def test_coordinator_blocks_on_stale_or_revoked_freshness(
    tmp_path: Path,
    snapshot: FreshnessSnapshot,
    reason: str,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    notifier = RecordingNotifier()
    try:
        coordinator = EmergencyCoordinator(
            failure_threshold=1,
            store=store,
            freshness_provider=lambda: snapshot,
            notifier=notifier,
            writer_id="coord-writer",
            clock=lambda: NOW,
        )
        coordinator.record_pg_result(False)
        status = coordinator.status()
        assert status.mode == "blocked"
        assert status.banner == "read_only"
        assert status.writable is False
        assert status.journal_available is False
        assert status.reason == reason
        assert ("emergency_blocked", reason) in notifier.events
        assert coordinator.remote_execution_gate.is_held is True
        meta = store.read_meta()
        assert meta["mode"] == "blocked"
        assert meta["owner_epoch"] == 0
    finally:
        store.close()


def test_coordinator_fail_closed_transitions_writable_emergency_to_blocked(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    notifier = RecordingNotifier()
    try:
        coordinator = EmergencyCoordinator(
            failure_threshold=1,
            store=store,
            freshness_provider=lambda: fresh_snapshot(),
            notifier=notifier,
            writer_id="coord-writer",
            clock=lambda: NOW,
        )
        coordinator.record_pg_result(False)
        assert coordinator.mode == "emergency"
        coordinator.fail_closed("corruption_detected")
        status = coordinator.status()
        assert status.mode == "blocked"
        assert status.banner == "read_only"
        assert status.writable is False
        assert status.journal_available is False
        assert status.reason == "corruption_detected"
        assert coordinator.fence is None
        assert coordinator.remote_execution_gate.is_held is True
        assert store.read_meta()["mode"] == "blocked"
        assert notifier.events[-1] == (
            "emergency_fail_closed",
            "corruption_detected",
        )
    finally:
        store.close()


def test_coordinator_refresh_blocks_when_freshness_becomes_stale(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    notifier = RecordingNotifier()
    state = {"snapshot": fresh_snapshot()}
    try:
        coordinator = EmergencyCoordinator(
            failure_threshold=1,
            store=store,
            freshness_provider=lambda: state["snapshot"],
            notifier=notifier,
            writer_id="coord-writer",
            clock=lambda: NOW,
        )
        coordinator.record_pg_result(False)
        assert coordinator.mode == "emergency"
        state["snapshot"] = FreshnessSnapshot(
            auth_at=NOW - timedelta(hours=1),
            policy_at=NOW,
            settings_at=NOW,
            secrets_at=NOW,
        )
        status = coordinator.refresh()
        assert status.mode == "blocked"
        assert status.writable is False
        assert status.reason == "stale_auth"
        assert ("emergency_fail_closed", "stale_auth") in notifier.events
    finally:
        store.close()


def test_coordinator_refresh_blocks_on_store_corruption(tmp_path: Path) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    notifier = RecordingNotifier()
    try:
        coordinator = EmergencyCoordinator(
            failure_threshold=1,
            store=store,
            freshness_provider=lambda: fresh_snapshot(),
            notifier=notifier,
            writer_id="coord-writer",
            clock=lambda: NOW,
        )
        coordinator.record_pg_result(False)
        assert coordinator.mode == "emergency"
        with store.write_transaction() as conn:
            conn.execute(
                "UPDATE emergency_schema_migrations SET checksum = ? WHERE version = 1",
                ("0" * 64,),
            )
        status = coordinator.refresh()
        assert status.mode == "blocked"
        assert status.writable is False
        assert status.reason == "schema_mismatch"
        assert ("emergency_blocked", "schema_mismatch") in notifier.events
    finally:
        store.close()


def test_coordinator_refresh_detects_lost_epoch_and_enters_read_only(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    notifier = RecordingNotifier()
    try:
        coordinator = EmergencyCoordinator(
            failure_threshold=1,
            store=store,
            freshness_provider=lambda: fresh_snapshot(),
            notifier=notifier,
            writer_id="coord-writer",
            clock=lambda: NOW,
        )
        coordinator.record_pg_result(False)
        assert coordinator.mode == "emergency"
        other_fence = store.claim_epoch("other-writer")
        assert other_fence.owner_epoch == 2
        status = coordinator.refresh()
        assert status.mode == "read_only"
        assert status.banner == "read_only"
        assert status.writable is False
        assert status.journal_available is False
        assert status.reason == "stale_epoch"
        assert ("emergency_read_only", "stale_epoch") in notifier.events
        assert coordinator.remote_execution_gate.is_held is True
    finally:
        store.close()


def test_emergency_status_defaults_are_frozen() -> None:
    status = EmergencyStatus()
    assert status.mode == "normal"
    assert status.banner is None
    assert status.auth_fresh is True
    with pytest.raises(AttributeError):
        status.mode = "blocked"  # ty: ignore[invalid-assignment]


def test_coordinator_self_heals_to_normal_after_brief_pg_outage(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    notifier = RecordingNotifier()
    try:
        coordinator = EmergencyCoordinator(
            failure_threshold=1,
            recovery_threshold=2,
            store=store,
            freshness_provider=lambda: fresh_snapshot(),
            notifier=notifier,
            writer_id="coord-writer",
            clock=lambda: NOW,
        )
        coordinator.record_pg_result(False)
        assert coordinator.mode == "emergency"
        assert coordinator.normal_write_gate.is_open is False
        assert store.read_meta()["journal_sequence"] == 0

        coordinator.record_pg_result(True)
        assert coordinator.mode == "emergency"
        assert coordinator.normal_write_gate.is_open is False

        coordinator.record_pg_result(True)
        status = coordinator.status()
        assert status.mode == "normal"
        assert status.banner is None
        assert status.writable is True
        assert status.reason is None
        assert coordinator.normal_write_gate.is_open is True
        assert coordinator.remote_execution_gate.is_open is True
        meta = store.read_meta()
        assert meta["mode"] == "normal"
        assert meta["last_sync_at"] == NOW.isoformat()
        assert ("emergency_recovered", "postgres_recovered") in notifier.events
    finally:
        store.close()


def test_coordinator_enters_recovering_when_emergency_journal_has_entries(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    notifier = RecordingNotifier()
    try:
        coordinator = EmergencyCoordinator(
            failure_threshold=1,
            recovery_threshold=2,
            store=store,
            freshness_provider=lambda: fresh_snapshot(),
            notifier=notifier,
            writer_id="coord-writer",
            clock=lambda: NOW,
        )
        coordinator.record_pg_result(False)
        assert coordinator.mode == "emergency"
        store.update_meta(journal_sequence=3)

        coordinator.record_pg_result(True)
        assert coordinator.mode == "emergency"
        coordinator.record_pg_result(True)
        status = coordinator.status()
        assert status.mode == "recovering"
        assert status.banner == "read_only"
        assert status.writable is False
        assert status.reason == "journal_replay_pending"
        assert status.journal_sequence == 3
        assert coordinator.normal_write_gate.is_open is False
        assert coordinator.remote_execution_gate.is_held is True
        assert store.read_meta()["mode"] == "recovering"

        completed = coordinator.complete_recovery(now=NOW)
        assert completed.mode == "normal"
        assert completed.writable is True
        assert completed.reason is None
        assert coordinator.normal_write_gate.is_open is True
        assert coordinator.remote_execution_gate.is_open is True
        assert store.read_meta()["mode"] == "normal"
        assert ("emergency_recovered", "replay_complete") in notifier.events
    finally:
        store.close()
