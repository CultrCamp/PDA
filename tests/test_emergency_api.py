"""Emergency status API tests (Issue #37)."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from pda_api.emergency import EmergencyRuntime, build_emergency_runtime
from pda_api.main import create_app
from pda_persistence.chat import TurnState, WorkerHealth
from pda_persistence.emergency import (
    EmergencyCipher,
    EmergencyCoordinator,
    EmergencyStore,
    FreshnessSnapshot,
    LowDiskError,
    ReplayConflict,
    ReplayReport,
    ReplayTarget,
    UnknownEffect,
)

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
ORIGIN = "http://testserver"
EMERGENCY_PATH = "/api/v1/ops/emergency"
AVAILABILITY_PATH = "/api/v1/ops/availability"
READY_PATH = "/health/ready"

EMERGENCY_FIELDS = {
    "mode",
    "banner",
    "writable",
    "owner_epoch",
    "snapshot_version",
    "snapshot_at",
    "journal_sequence",
    "journal_available",
    "auth_fresh",
    "policy_fresh",
    "settings_fresh",
    "secrets_fresh",
    "reason",
    "replay",
}


def _authorize(owner_id: UUID):
    async def authorize(_request: Request) -> UUID:
        return owner_id

    return authorize


def _fresh_snapshot() -> FreshnessSnapshot:
    return FreshnessSnapshot(
        auth_at=NOW,
        policy_at=NOW,
        settings_at=NOW,
        secrets_at=NOW,
    )


def _normal_coordinator() -> EmergencyCoordinator:
    def factory() -> EmergencyStore:
        raise AssertionError("store must not be opened in normal mode")

    return EmergencyCoordinator(
        failure_threshold=3,
        store_factory=factory,
        clock=lambda: NOW,
    )


def _read_only_coordinator() -> EmergencyCoordinator:
    def factory() -> EmergencyStore:
        raise AssertionError("store must not be opened when quiesce times out")

    coordinator = EmergencyCoordinator(
        failure_threshold=1,
        quiesce_timeout=0.0,
        store_factory=factory,
        clock=lambda: NOW,
    )
    with coordinator.normal_write_gate.write():
        coordinator.record_pg_result(False)
    return coordinator


def _blocked_coordinator() -> EmergencyCoordinator:
    def factory() -> EmergencyStore:
        raise LowDiskError("low disk")

    coordinator = EmergencyCoordinator(
        failure_threshold=1,
        store_factory=factory,
        clock=lambda: NOW,
    )
    coordinator.record_pg_result(False)
    return coordinator


@contextmanager
def _emergency_coordinator(tmp_path: Path) -> Generator[EmergencyCoordinator]:
    cipher = EmergencyCipher.open(
        tmp_path / "emergency-keys.json",
        1,
        create_if_missing=True,
    )
    store = EmergencyStore(
        tmp_path / "emergency.sqlite",
        cipher,
        writer_id="coord-writer",
        min_free_bytes=0,
    )
    try:
        coordinator = EmergencyCoordinator(
            failure_threshold=1,
            store=store,
            freshness_provider=_fresh_snapshot,
            writer_id="coord-writer",
            clock=lambda: NOW,
        )
        coordinator.record_pg_result(False)
        yield coordinator
    finally:
        store.close()


@contextmanager
def _recovering_coordinator(tmp_path: Path) -> Generator[EmergencyCoordinator]:
    with _emergency_coordinator(tmp_path) as coordinator:
        store = coordinator.store
        assert store is not None
        store.update_meta(journal_sequence=1)
        coordinator.record_pg_result(True)
        coordinator.record_pg_result(True)
        assert coordinator.mode == "recovering"
        yield coordinator


def _degraded_report() -> ReplayReport:
    return ReplayReport(
        status="degraded",
        frozen_sequence=4,
        applied_count=2,
        skipped_duplicate_count=1,
        tombstone_first_count=1,
        conflicts=(
            ReplayConflict(
                sequence=3,
                operation_id="secret-op-id",
                entity_type="persona",
                entity_id="secret-entity-id",
                expected_version=1,
                target_version=2,
                reason="version_mismatch",
            ),
        ),
        unknown_effects=(
            UnknownEffect(
                sequence=4,
                operation_id="secret-unknown-op",
                entity_type="job",
                entity_id="secret-job-id",
                action="ack",
            ),
        ),
        checksum_verified=False,
        measured_rpo_seconds=60.0,
        measured_rto_seconds=30.0,
        loss_window_seconds=120.0,
        failure_reason="conflicts_detected",
    )


def _completed_report() -> ReplayReport:
    return ReplayReport(
        status="completed",
        frozen_sequence=3,
        applied_count=3,
        skipped_duplicate_count=1,
        tombstone_first_count=1,
        conflicts=(),
        unknown_effects=(),
        checksum_verified=True,
        measured_rpo_seconds=12.5,
        measured_rto_seconds=1.5,
        loss_window_seconds=20.0,
    )


class _ReadyDiagnostics:
    async def worker_health(self) -> WorkerHealth:
        return WorkerHealth(status="ready", heartbeat_age_seconds=1.0)

    async def job_counts(self, owner_id: UUID) -> dict[TurnState, int]:
        del owner_id
        return {}


def _ready_app() -> FastAPI:
    app = create_app()
    app.state.diagnostics = _ReadyDiagnostics()
    return app


def _write_gate_app(owner_id: UUID) -> FastAPI:
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    app.state.diagnostics = _ReadyDiagnostics()

    @app.get("/api/v1/test/read")
    async def test_read() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/api/v1/test/write")
    async def test_write() -> dict[str, bool]:
        return {"ok": True}

    return app


def _assert_no_emergency_material(text: str, tmp_path: Path | None = None) -> None:
    if tmp_path is not None:
        assert str(tmp_path) not in text
    for forbidden in ("emergency-keys", "emergency.sqlite", "coord-writer"):
        assert forbidden not in text


def test_emergency_requires_owner_auth_and_disables_cache() -> None:
    with TestClient(create_app()) as client:
        response = client.get(EMERGENCY_PATH)
    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"


def test_emergency_defaults_when_coordinator_is_unconfigured() -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get(EMERGENCY_PATH)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    assert set(body) == EMERGENCY_FIELDS
    assert body == {
        "mode": "normal",
        "banner": None,
        "writable": False,
        "owner_epoch": 0,
        "snapshot_version": 0,
        "snapshot_at": None,
        "journal_sequence": 0,
        "journal_available": False,
        "auth_fresh": False,
        "policy_fresh": False,
        "settings_fresh": False,
        "secrets_fresh": False,
        "reason": "unconfigured",
        "replay": None,
    }
    _assert_no_emergency_material(response.text)


def test_emergency_reports_normal_coordinator() -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    app.state.emergency_coordinator = _normal_coordinator()
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get(EMERGENCY_PATH)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    assert set(body) == EMERGENCY_FIELDS
    assert body["mode"] == "normal"
    assert body["banner"] is None
    assert body["writable"] is True
    assert body["journal_available"] is False
    assert body["reason"] is None
    _assert_no_emergency_material(response.text)


def test_emergency_reports_live_writable_emergency_status(tmp_path: Path) -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    with _emergency_coordinator(tmp_path) as coordinator:
        app.state.emergency_coordinator = coordinator
        with TestClient(app, base_url=ORIGIN) as client:
            response = client.get(EMERGENCY_PATH)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    assert set(body) == EMERGENCY_FIELDS
    assert body == {
        "mode": "emergency",
        "banner": "emergency",
        "writable": True,
        "owner_epoch": 1,
        "snapshot_version": 0,
        "snapshot_at": None,
        "journal_sequence": 0,
        "journal_available": True,
        "auth_fresh": True,
        "policy_fresh": True,
        "settings_fresh": True,
        "secrets_fresh": True,
        "reason": "postgres_unavailable",
        "replay": None,
    }
    _assert_no_emergency_material(response.text, tmp_path)


def test_emergency_reports_read_only_status() -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    app.state.emergency_coordinator = _read_only_coordinator()
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get(EMERGENCY_PATH)
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "read_only"
    assert body["banner"] == "read_only"
    assert body["writable"] is False
    assert body["journal_available"] is False
    assert body["reason"] == "quiesce_timeout"
    _assert_no_emergency_material(response.text)


def test_emergency_reports_blocked_status() -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    app.state.emergency_coordinator = _blocked_coordinator()
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get(EMERGENCY_PATH)
    assert response.status_code == 200
    body = response.json()
    assert body["mode"] == "blocked"
    assert body["banner"] == "read_only"
    assert body["writable"] is False
    assert body["journal_available"] is False
    assert body["reason"] == "low_disk"
    _assert_no_emergency_material(response.text)


def test_readiness_emergency_banner_is_none_when_unconfigured() -> None:
    with TestClient(_ready_app()) as client:
        response = client.get(READY_PATH)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["mode"] == "normal"
    assert body["database"] == "ok"
    assert body["worker"] == "ready"
    assert body.get("emergency_banner") is None


def test_readiness_emergency_banner_reflects_coordinator(tmp_path: Path) -> None:
    app = _ready_app()
    app.state.emergency_coordinator = _normal_coordinator()
    with TestClient(app) as client:
        response = client.get(READY_PATH)
    assert response.status_code == 200
    assert response.json()["emergency_banner"] is None

    app = _ready_app()
    app.state.emergency_coordinator = _read_only_coordinator()
    with TestClient(app) as client:
        response = client.get(READY_PATH)
    assert response.status_code == 200
    assert response.json()["emergency_banner"] == "read_only"

    app = _ready_app()
    app.state.emergency_coordinator = _blocked_coordinator()
    with TestClient(app) as client:
        response = client.get(READY_PATH)
    assert response.status_code == 200
    assert response.json()["emergency_banner"] == "read_only"

    with _emergency_coordinator(tmp_path) as coordinator:
        app = _ready_app()
        app.state.emergency_coordinator = coordinator
        with TestClient(app) as client:
            response = client.get(READY_PATH)
    assert response.status_code == 200
    assert response.json()["emergency_banner"] == "emergency"


def test_availability_journal_tracks_coordinator_state(tmp_path: Path) -> None:
    owner_id = uuid4()
    normal_app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    normal_app.state.emergency_coordinator = _normal_coordinator()
    with TestClient(normal_app, base_url=ORIGIN) as client:
        response = client.get(AVAILABILITY_PATH)
    assert response.status_code == 200
    assert response.json()["local"]["journal"] == "unavailable"

    with _emergency_coordinator(tmp_path) as coordinator:
        app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
        app.state.emergency_coordinator = coordinator
        with TestClient(app, base_url=ORIGIN) as client:
            available = client.get(AVAILABILITY_PATH)
            assert available.status_code == 200
            assert available.json()["local"]["journal"] == "available"

            coordinator.fail_closed("corruption_detected")
            blocked = client.get(AVAILABILITY_PATH)
            assert blocked.status_code == 200
            assert blocked.json()["local"]["journal"] == "unavailable"

    read_only_app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    read_only_app.state.emergency_coordinator = _read_only_coordinator()
    with TestClient(read_only_app, base_url=ORIGIN) as client:
        response = client.get(AVAILABILITY_PATH)
    assert response.status_code == 200
    assert response.json()["local"]["journal"] == "unavailable"


def test_write_gate_rejects_normal_mutations_when_closed() -> None:
    app = _write_gate_app(uuid4())
    app.state.emergency_coordinator = _read_only_coordinator()
    with TestClient(app, base_url=ORIGIN) as client:
        rejected = client.post("/api/v1/test/write")
        assert rejected.status_code == 503
        assert rejected.json() == {"error": "emergency_read_only"}
        assert rejected.headers["Cache-Control"] == "no-store"

        allowed_read = client.get("/api/v1/test/read")
        assert allowed_read.status_code == 200
        assert allowed_read.json() == {"ok": True}

        emergency = client.get(EMERGENCY_PATH)
        assert emergency.status_code == 200
        assert emergency.json()["mode"] == "read_only"

        ready = client.get(READY_PATH)
        assert ready.status_code == 200
        assert ready.json()["emergency_banner"] == "read_only"

        exempt_ops_mutation = client.post(EMERGENCY_PATH)
        assert exempt_ops_mutation.status_code == 405


def test_write_gate_passes_through_when_open_or_unconfigured() -> None:
    for coordinator in (None, _normal_coordinator()):
        app = _write_gate_app(uuid4())
        app.state.emergency_coordinator = coordinator
        with TestClient(app, base_url=ORIGIN) as client:
            response = client.post("/api/v1/test/write")
        assert response.status_code == 200
        assert response.json() == {"ok": True}


def test_build_emergency_runtime_rejects_chat_key_ring(tmp_path: Path) -> None:
    chat_keys = tmp_path / "chat-keys.json"
    with pytest.raises(ValueError, match="separate"):
        build_emergency_runtime(
            tmp_path / "emergency.sqlite3",
            chat_keys,
            chat_keys_ref=chat_keys,
        )
    assert not chat_keys.exists()
    assert not (tmp_path / "emergency.sqlite3").exists()


def test_build_emergency_runtime_creates_separate_key_ring(tmp_path: Path) -> None:
    emergency_dir = tmp_path / "emergency"
    chat_keys = tmp_path / "chat-keys.json"
    runtime = build_emergency_runtime(
        emergency_dir / "emergency.sqlite3",
        emergency_dir / "emergency-keys.json",
        chat_keys_ref=chat_keys,
        min_free_bytes=0,
    )
    try:
        assert isinstance(runtime, EmergencyRuntime)
        assert runtime.store.is_writer
        assert runtime.coordinator.status().mode == "normal"
        assert runtime.coordinator.normal_write_gate.is_open
        assert runtime.replayer is None
        assert (emergency_dir / "emergency.sqlite3").is_file()
        assert (emergency_dir / "emergency-keys.json").is_file()
    finally:
        runtime.store.close()


def test_build_emergency_runtime_wires_replay_target_and_resumes_recovery(
    tmp_path: Path,
) -> None:
    emergency_dir = tmp_path / "emergency"
    db_path = emergency_dir / "emergency.sqlite3"
    key_path = emergency_dir / "emergency-keys.json"
    first = build_emergency_runtime(db_path, key_path, min_free_bytes=0)
    try:
        first.store.update_meta(mode="recovering")
    finally:
        first.store.close()

    target = cast(ReplayTarget, object())
    runtime = build_emergency_runtime(
        db_path,
        key_path,
        min_free_bytes=0,
        replay_target=target,
    )
    try:
        assert runtime.replayer is not None
        assert runtime.coordinator.mode == "recovering"
        assert runtime.coordinator.normal_write_gate.is_open is False
        assert runtime.coordinator.remote_execution_gate.is_held is True
    finally:
        runtime.store.close()


def test_emergency_reports_replay_summary_without_sensitive_ids(
    tmp_path: Path,
) -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    with _recovering_coordinator(tmp_path) as coordinator:
        app.state.emergency_coordinator = coordinator
        app.state.emergency_replay_report = _degraded_report()
        with TestClient(app, base_url=ORIGIN) as client:
            response = client.get(EMERGENCY_PATH)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    assert set(body) == EMERGENCY_FIELDS
    assert body["replay"] == {
        "status": "degraded",
        "frozen_sequence": 4,
        "applied_count": 2,
        "skipped_duplicate_count": 1,
        "tombstone_first_count": 1,
        "conflict_count": 1,
        "unknown_effect_count": 1,
        "checksum_verified": False,
        "measured_rpo_seconds": 60.0,
        "measured_rto_seconds": 30.0,
        "loss_window_seconds": 120.0,
    }
    for forbidden in (
        "secret-op-id",
        "secret-entity-id",
        "secret-unknown-op",
        "secret-job-id",
        "persona",
        "version_mismatch",
    ):
        assert forbidden not in response.text
    _assert_no_emergency_material(response.text, tmp_path)


def test_emergency_reports_replay_summary_from_coordinator_report(
    tmp_path: Path,
) -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    with _recovering_coordinator(tmp_path) as coordinator:
        coordinator.record_replay_report(_completed_report())
        app.state.emergency_coordinator = coordinator
        with TestClient(app, base_url=ORIGIN) as client:
            response = client.get(EMERGENCY_PATH)
    assert response.status_code == 200
    body = response.json()
    assert body["replay"]["status"] == "completed"
    assert body["replay"]["frozen_sequence"] == 3
    assert body["replay"]["applied_count"] == 3
    assert body["replay"]["conflict_count"] == 0
    assert body["replay"]["unknown_effect_count"] == 0
    assert body["replay"]["checksum_verified"] is True
    _assert_no_emergency_material(response.text, tmp_path)


def test_degraded_replay_keeps_recovering_gates_closed(tmp_path: Path) -> None:
    owner_id = uuid4()
    app = _write_gate_app(owner_id)
    with _recovering_coordinator(tmp_path) as coordinator:
        report = _degraded_report()
        coordinator.record_replay_report(report, reason=report.failure_reason)
        app.state.emergency_coordinator = coordinator
        app.state.emergency_replay_report = report
        with TestClient(app, base_url=ORIGIN) as client:
            emergency = client.get(EMERGENCY_PATH)
            rejected = client.post("/api/v1/test/write")
            allowed = client.get("/api/v1/test/read")
    assert emergency.status_code == 200
    body = emergency.json()
    assert body["mode"] == "recovering"
    assert body["banner"] == "read_only"
    assert body["writable"] is False
    assert body["reason"] == "conflicts_detected"
    assert body["replay"]["status"] == "degraded"
    assert rejected.status_code == 503
    assert rejected.json() == {"error": "emergency_read_only"}
    assert rejected.headers["Cache-Control"] == "no-store"
    assert allowed.status_code == 200


def test_completed_replay_summary_retained_after_return_to_normal(
    tmp_path: Path,
) -> None:
    owner_id = uuid4()
    app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    with _recovering_coordinator(tmp_path) as coordinator:
        report = _completed_report()
        app.state.emergency_coordinator = coordinator
        app.state.emergency_replay_report = report
        status = coordinator.complete_recovery(now=NOW)
        assert status.mode == "normal"
        with TestClient(app, base_url=ORIGIN) as client:
            response = client.get(EMERGENCY_PATH)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    assert body["mode"] == "normal"
    assert body["banner"] is None
    assert body["writable"] is True
    assert body["replay"] == {
        "status": "completed",
        "frozen_sequence": 3,
        "applied_count": 3,
        "skipped_duplicate_count": 1,
        "tombstone_first_count": 1,
        "conflict_count": 0,
        "unknown_effect_count": 0,
        "checksum_verified": True,
        "measured_rpo_seconds": 12.5,
        "measured_rto_seconds": 1.5,
        "loss_window_seconds": 20.0,
    }
    _assert_no_emergency_material(response.text, tmp_path)
