"""Backup and restore API tests (Issue #40)."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from pda_api.backup import (
    BackupRuntime,
    build_auth_backup_wiring,
    build_backup_runtime,
    build_redis_rebuilder,
)
from pda_api.main import create_app
from pda_persistence.auth_restore import AuthBackupManifest
from pda_persistence.auth_store import MemoryNormalizedAuthStore, NormalizedAuthTx
from pda_persistence.emergency import (
    ARTIFACT_POSTGRES_EXPORT,
    AUTH_BACKUP_SCHEMA_VERSION,
    AssetEntry,
    BackupConflictError,
    BackupError,
    BackupPolicy,
    BackupService,
    BoundaryVerifier,
    CharacterBoundaryVerifier,
    EmergencyCipher,
    EmergencyCoordinator,
    EmergencyStore,
    FreshnessSnapshot,
    KeyCustodyError,
    ReceiptState,
    RestoreVerifier,
    SnapshotEntity,
    SnapshotProjector,
    TombstoneApplyResult,
    TombstoneRecord,
)

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
BOUNDARY_CFG_VERSION = "emergency-schema:1:secrets:3"
ORIGIN = "http://testserver"
STATUS_PATH = "/api/v1/ops/backup/status"
BACKUP_PATH = "/api/v1/ops/backup"
RESTORE_PATH = "/api/v1/ops/restore"

STATUS_FIELDS = {
    "configured",
    "reason",
    "scope",
    "rpo_target_seconds",
    "rto_target_seconds",
    "restore_limits",
    "post_retention_policy",
    "snapshot_recovery_point_at",
    "regular_backup_recovery_point_at",
    "measured_rpo_seconds",
    "measured_rto_seconds",
    "loss_window_seconds",
    "last_backup",
    "last_restore",
    "failures",
    "conflicts",
}

BACKUP_RESULT_FIELDS = {
    "backup_id",
    "status",
    "created_at",
    "artifact_count",
    "tombstone_count",
    "pruned_count",
    "offsite_status",
    "duration_seconds",
    "failure_reason",
}

RESTORE_CHECK_FIELDS = {
    "manifest_checksum",
    "artifact_checksums",
    "schema",
    "auth_identity",
    "revocations",
    "key_custody",
    "secret_rotation",
    "indexes",
    "job_state",
    "tombstones",
    "duplicate_effects",
    "redis_rebuild",
    "boundary",
}

RESTORE_REPORT_FIELDS = {
    "backup_id",
    "status",
    "transition_ready",
    "checks",
    "tombstones_reapplied",
    "resurrection_blocked",
    "duplicate_effects_blocked",
    "unknown_effects",
    "conflicts",
    "measured_rpo_seconds",
    "measured_rto_seconds",
    "loss_window_seconds",
    "snapshot_recovery_point_at",
    "regular_backup_recovery_point_at",
    "failure_reason",
}


class FakePostgresExport:
    def export_logical(self) -> bytes:
        return b'{"logical":true}'


class FakeConfigExport:
    def export_config(self) -> Mapping[str, Any]:
        return {"secret_generation": 3, "server": {"timezone": "UTC"}}


class FakeAssetManifest:
    def list_assets(self) -> Sequence[AssetEntry]:
        return [
            AssetEntry(
                asset_id="live2d-main",
                kind="live2d_model",
                sha256="a" * 64,
                size_bytes=1234,
            )
        ]


class FakeAuthManifest:
    def capture(self) -> AuthBackupManifest:
        return AuthBackupManifest(
            revocation_high_water=0,
            audit_row_count=0,
            schema_version=AUTH_BACKUP_SCHEMA_VERSION,
            captured_at=NOW,
            revocations=[],
            revocation_count=0,
        )


class FakeTombstoneSink:
    def existing_tombstones(self) -> frozenset[tuple[str, str]]:
        return frozenset()

    def entity_present(self, entity_type: str, entity_id: str) -> bool:
        del entity_type, entity_id
        return False

    def apply_tombstone(self, record: TombstoneRecord) -> TombstoneApplyResult:
        del record
        return "applied"


class FakeJobState:
    def summarize(self) -> Mapping[str, int]:
        return {"pending": 1, "completed": 2}

    def block_completed(self) -> int:
        return 0


class FakeIndexVerifier:
    def verify(self) -> bool:
        return True


class FakeRedisRebuilder:
    def rebuild(self) -> bool:
        return True


class FakeReceiptTarget:
    def receipt_state(self, entry: Any) -> ReceiptState:
        del entry
        return "not_started"


class FakeAuthRunner:
    def __call__(self, auth_manifest: dict[str, Any]) -> object:
        del auth_manifest
        return SimpleNamespace(restore_guard_active=False)


class _MemoryAuthSource:
    """Minimal AuthService-like transaction source for adapter tests."""

    def __init__(self, store: MemoryNormalizedAuthStore) -> None:
        self._store = store

    def transaction(self) -> AbstractAsyncContextManager[NormalizedAuthTx]:
        return self._store.transaction()


@dataclass
class Providers:
    postgres: FakePostgresExport = field(default_factory=FakePostgresExport)
    config: FakeConfigExport = field(default_factory=FakeConfigExport)
    assets: FakeAssetManifest = field(default_factory=FakeAssetManifest)
    auth: FakeAuthManifest = field(default_factory=FakeAuthManifest)
    tombstones: FakeTombstoneSink = field(default_factory=FakeTombstoneSink)
    jobs: FakeJobState = field(default_factory=FakeJobState)
    indexes: FakeIndexVerifier = field(default_factory=FakeIndexVerifier)
    redis: FakeRedisRebuilder = field(default_factory=FakeRedisRebuilder)
    target: FakeReceiptTarget = field(default_factory=FakeReceiptTarget)
    auth_runner: FakeAuthRunner = field(default_factory=FakeAuthRunner)


@dataclass
class RuntimeFixture:
    runtime: BackupRuntime
    service: BackupService
    verifier: RestoreVerifier
    store: EmergencyStore
    backup_cipher: EmergencyCipher
    providers: Providers
    backup_root: Path


def _build_runtime(
    tmp_path: Path,
    *,
    policy: BackupPolicy | None = None,
    boundary_verifier: BoundaryVerifier | None = None,
    character_boundary: bool = False,
) -> RuntimeFixture:
    cipher = EmergencyCipher.open(
        tmp_path / "emergency-keys.json", 1, create_if_missing=True
    )
    store = EmergencyStore(
        tmp_path / "state" / "emergency.sqlite",
        cipher,
        writer_id="writer-1",
        min_free_bytes=0,
    )
    backup_cipher = EmergencyCipher(
        tmp_path / "backup-keys.json", 1, create_if_missing=True
    )
    backup_root = tmp_path / "backups"
    providers = Providers()
    service = BackupService(
        store,
        backup_cipher,
        backup_root,
        chat_keys_ref=tmp_path / "chat-keys.json",
        emergency_keys_ref=cipher.key_path,
        postgres_export=providers.postgres,
        config_export=providers.config,
        asset_manifest=providers.assets,
        auth_manifest=providers.auth,
        job_state=providers.jobs,
        policy=policy,
        tombstone_sink=providers.tombstones,
    )
    resolved_boundary = boundary_verifier
    if resolved_boundary is None and character_boundary:
        resolved_boundary = CharacterBoundaryVerifier(store=store)
    verifier = RestoreVerifier(
        store,
        backup_cipher,
        backup_root,
        auth_restore_runner=providers.auth_runner,
        tombstone_sink=providers.tombstones,
        job_state=providers.jobs,
        index_verifier=providers.indexes,
        redis_rebuilder=providers.redis,
        target=providers.target,
        boundary_verifier=resolved_boundary,
        policy=policy,
    )
    runtime = BackupRuntime(
        service=service,
        verifier=verifier,
        policy_view=service.policy.to_view(),
    )
    return RuntimeFixture(
        runtime=runtime,
        service=service,
        verifier=verifier,
        store=store,
        backup_cipher=backup_cipher,
        providers=providers,
        backup_root=backup_root,
    )


def _authorize(owner_id: UUID):
    async def authorize(_request: Request) -> UUID:
        return owner_id

    return authorize


def _app(
    owner_id: UUID | None = None, *, runtime: BackupRuntime | None = None
) -> FastAPI:
    if owner_id is None:
        app = create_app()
    else:
        app = create_app(authorize=_authorize(owner_id), origin=ORIGIN)
    if runtime is not None:
        app.state.backup_runtime = runtime
    return app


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


def _recovering_coordinator(store: EmergencyStore) -> EmergencyCoordinator:
    coordinator = EmergencyCoordinator(
        failure_threshold=1,
        store=store,
        freshness_provider=lambda: FreshnessSnapshot(
            auth_at=NOW,
            policy_at=NOW,
            settings_at=NOW,
            secrets_at=NOW,
        ),
        writer_id="writer-1",
        clock=lambda: NOW,
    )
    coordinator.record_pg_result(False)
    assert coordinator.mode == "emergency"
    store.update_meta(journal_sequence=1)
    coordinator.record_pg_result(True)
    coordinator.record_pg_result(True)
    assert coordinator.mode == "recovering"
    return coordinator


def _assert_no_sensitive_material(text: str, tmp_path: Path) -> None:
    for forbidden in (
        tmp_path.name,
        "backups",
        "backup-keys",
        "emergency-keys",
        "emergency.sqlite",
        "chat-keys",
        "writer-1",
        "secret_generation",
        "ciphertext",
        "backup_root",
    ):
        assert forbidden not in text


def _boundary_entities(
    *, provenance_character_id: str = "char-1"
) -> list[SnapshotEntity]:
    return [
        SnapshotEntity(
            entity_type="character",
            entity_id="char-1",
            payload={
                "character_id": "char-1",
                "bundle_version": 2,
                "active_epoch": 4,
                "live2d_asset_ref": "live2d-main",
                "personality_version": "1",
                "voice_binding_ref": "voice-main",
                "secret_ref": "secret://provider/main",
                "config_version": BOUNDARY_CFG_VERSION,
            },
            entity_version=2,
        ),
        SnapshotEntity(
            entity_type="active_character",
            entity_id="active",
            payload={
                "character_id": "char-1",
                "bundle_version": 2,
                "active_epoch": 4,
                "config_version": BOUNDARY_CFG_VERSION,
            },
            entity_version=1,
        ),
        SnapshotEntity(
            entity_type="config",
            entity_id="config",
            payload={"config_version": BOUNDARY_CFG_VERSION},
            entity_version=1,
        ),
        SnapshotEntity(
            entity_type="memory",
            entity_id="memory-1",
            payload={
                "summary": "likes tea",
                "provenance_character_id": provenance_character_id,
            },
            scope_kind="character",
            character_id="char-1",
            entity_version=1,
        ),
    ]


def test_backup_status_requires_owner_auth_and_disables_cache() -> None:
    with TestClient(create_app()) as client:
        response = client.get(STATUS_PATH)
    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"


def test_backup_status_unconfigured_reports_defaults_without_sensitive_material(
    tmp_path: Path,
) -> None:
    app = _app(uuid4())
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.get(STATUS_PATH)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    body = response.json()
    assert set(body) == STATUS_FIELDS
    assert body["configured"] is False
    assert body["reason"] == "unconfigured"
    assert body["scope"]["redis_backed_up"] is False
    assert body["scope"]["snapshot_scope"] != body["scope"]["regular_backup_scope"]
    assert body["rpo_target_seconds"] == 86400
    assert body["rto_target_seconds"] == 3600
    assert body["restore_limits"] == {
        "max_artifact_bytes": 512 * 1024 * 1024,
        "owner_authenticated": True,
        "restore_guard_fail_closed": True,
    }
    assert body["post_retention_policy"] == {
        "tombstone_reapply": True,
        "backup_retention_days": 30,
        "backup_retention_count": 7,
        "offsite_enabled": False,
        "external_provider_copies_removed": False,
    }
    assert body["snapshot_recovery_point_at"] is None
    assert body["regular_backup_recovery_point_at"] is None
    assert body["measured_rpo_seconds"] is None
    assert body["measured_rto_seconds"] is None
    assert body["loss_window_seconds"] is None
    assert body["last_backup"] is None
    assert body["last_restore"] is None
    assert body["failures"] == []
    assert body["conflicts"] == []
    _assert_no_sensitive_material(response.text, tmp_path)


def test_backup_status_configured_reports_scope_limits_and_last_operations(
    tmp_path: Path,
) -> None:
    policy = BackupPolicy(
        retention_count=3,
        retention_days=10,
        rpo_target_seconds=1000,
        rto_target_seconds=200,
        max_artifact_bytes=1_000_000,
        offsite_enabled=False,
    )
    fixture = _build_runtime(tmp_path, policy=policy)
    app = _app(uuid4(), runtime=fixture.runtime)
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            before = client.get(STATUS_PATH)
            assert before.status_code == 200
            before_body = before.json()
            assert before_body["configured"] is True
            assert before_body["reason"] is None
            assert before_body["last_backup"] is None
            assert before_body["last_restore"] is None

            created = client.post(BACKUP_PATH, headers={"Origin": ORIGIN})
            assert created.status_code == 200
            backup_id = created.json()["backup_id"]

            restored = client.post(
                RESTORE_PATH,
                json={"backup_id": backup_id},
                headers={"Origin": ORIGIN},
            )
            assert restored.status_code == 200
            assert restored.json()["transition_ready"] is True

            response = client.get(STATUS_PATH)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        body = response.json()
        assert set(body) == STATUS_FIELDS
        assert body["configured"] is True
        assert body["reason"] is None
        scope = body["scope"]
        assert scope["redis_backed_up"] is False
        assert scope["snapshot_scope"] != scope["regular_backup_scope"]
        assert "redis" not in scope["snapshot_scope"]
        assert "redis" not in scope["regular_backup_scope"]
        assert body["rpo_target_seconds"] == 1000
        assert body["rto_target_seconds"] == 200
        assert body["restore_limits"]["max_artifact_bytes"] == 1_000_000
        assert body["post_retention_policy"]["backup_retention_days"] == 10
        assert body["post_retention_policy"]["backup_retention_count"] == 3
        assert body["last_backup"]["backup_id"] == backup_id
        assert body["last_backup"]["kind"] == "regular"
        assert body["last_backup"]["offsite_status"] == "disabled"
        assert body["last_backup"]["artifact_count"] == 5
        assert body["last_restore"]["backup_id"] == backup_id
        assert body["last_restore"]["transition_ready"] is True
        assert body["last_restore"]["failure_reason"] is None
        assert body["regular_backup_recovery_point_at"] is not None
        assert body["snapshot_recovery_point_at"] is None
        assert body["measured_rpo_seconds"] is not None
        assert body["measured_rto_seconds"] is not None
        assert body["loss_window_seconds"] is not None
        assert body["failures"] == []
        assert body["conflicts"] == []
        _assert_no_sensitive_material(response.text, tmp_path)
    finally:
        fixture.store.close()


def test_backup_create_requires_owner_auth() -> None:
    with TestClient(create_app()) as client:
        response = client.post(BACKUP_PATH, headers={"Origin": ORIGIN})
    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"


def test_backup_create_returns_scalar_result(tmp_path: Path) -> None:
    fixture = _build_runtime(tmp_path)
    app = _app(uuid4(), runtime=fixture.runtime)
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            response = client.post(BACKUP_PATH, headers={"Origin": ORIGIN})
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        body = response.json()
        assert set(body) == BACKUP_RESULT_FIELDS
        assert body["status"] == "completed"
        assert body["artifact_count"] == 5
        assert body["tombstone_count"] == 0
        assert body["pruned_count"] == 0
        assert body["offsite_status"] == "disabled"
        assert body["failure_reason"] is None
        assert body["duration_seconds"] >= 0.0
        assert (fixture.backup_root / body["backup_id"]).is_dir()
        _assert_no_sensitive_material(response.text, tmp_path)
    finally:
        fixture.store.close()


def test_backup_create_unconfigured_returns_503() -> None:
    app = _app(uuid4())
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.post(BACKUP_PATH, headers={"Origin": ORIGIN})
    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "error": "backup_unavailable",
        "reason": "unconfigured",
    }


def test_backup_create_maps_conflict_and_failure_to_safe_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = _build_runtime(tmp_path)
    app = _app(uuid4(), runtime=fixture.runtime)
    try:

        def raise_conflict(owner_id: object) -> object:
            del owner_id
            raise BackupConflictError("backup_id_collision")

        monkeypatch.setattr(fixture.service, "create_backup", raise_conflict)
        with TestClient(app, base_url=ORIGIN) as client:
            conflict = client.post(BACKUP_PATH, headers={"Origin": ORIGIN})
        assert conflict.status_code == 409
        assert conflict.headers["Cache-Control"] == "no-store"
        assert conflict.json() == {
            "error": "backup_conflict",
            "reason": "backup_id_collision",
        }

        def raise_failure(owner_id: object) -> object:
            del owner_id
            raise BackupError(f"failed at {tmp_path}")

        monkeypatch.setattr(fixture.service, "create_backup", raise_failure)
        with TestClient(app, base_url=ORIGIN) as client:
            failure = client.post(BACKUP_PATH, headers={"Origin": ORIGIN})
        assert failure.status_code == 503
        assert failure.headers["Cache-Control"] == "no-store"
        assert failure.json() == {
            "error": "backup_failed",
            "reason": "backup_failed",
        }
        _assert_no_sensitive_material(failure.text, tmp_path)
    finally:
        fixture.store.close()


def test_restore_requires_owner_auth() -> None:
    with TestClient(create_app()) as client:
        response = client.post(
            RESTORE_PATH,
            json={"backup_id": "bkp-20270102-abcdef12"},
            headers={"Origin": ORIGIN},
        )
    assert response.status_code == 401
    assert response.headers["Cache-Control"] == "no-store"


def test_restore_unconfigured_returns_503() -> None:
    app = _app(uuid4())
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.post(
            RESTORE_PATH,
            json={"backup_id": "bkp-20270102-abcdef12"},
            headers={"Origin": ORIGIN},
        )
    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "error": "backup_unavailable",
        "reason": "unconfigured",
    }


def test_restore_rejects_invalid_backup_id(tmp_path: Path) -> None:
    fixture = _build_runtime(tmp_path)
    app = _app(uuid4(), runtime=fixture.runtime)
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            for backup_id in ("../etc", "..\\etc", "/etc/passwd", "UPPER", "short"):
                response = client.post(
                    RESTORE_PATH,
                    json={"backup_id": backup_id},
                    headers={"Origin": ORIGIN},
                )
                assert response.status_code == 422
    finally:
        fixture.store.close()


def test_restore_blocked_when_emergency_mode_active(tmp_path: Path) -> None:
    fixture = _build_runtime(tmp_path)
    app = _app(uuid4(), runtime=fixture.runtime)
    app.state.emergency_coordinator = _read_only_coordinator()
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            response = client.post(
                RESTORE_PATH,
                json={"backup_id": "bkp-20270102-abcdef12"},
                headers={"Origin": ORIGIN},
            )
        assert response.status_code == 503
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == {
            "error": "emergency_active",
            "reason": "emergency_mode_active",
        }
    finally:
        fixture.store.close()


def test_restore_blocked_when_recovering_mode_active(tmp_path: Path) -> None:
    fixture = _build_runtime(tmp_path)
    app = _app(uuid4(), runtime=fixture.runtime)
    app.state.emergency_coordinator = _recovering_coordinator(fixture.store)
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            response = client.post(
                RESTORE_PATH,
                json={"backup_id": "bkp-20270102-abcdef12"},
                headers={"Origin": ORIGIN},
            )
        assert response.status_code == 503
        assert response.headers["Cache-Control"] == "no-store"
        assert response.json() == {
            "error": "emergency_active",
            "reason": "emergency_mode_active",
        }
    finally:
        fixture.store.close()


def test_build_backup_runtime_enforces_separate_backup_key_custody(
    tmp_path: Path,
) -> None:
    fixture = _build_runtime(tmp_path)
    projector = SnapshotProjector(fixture.store)
    custody_dir = tmp_path / "custody"
    chat_keys = custody_dir / "chat-keys.json"
    emergency_keys = custody_dir / "emergency-keys.json"
    backup_root = tmp_path / "runtime-backups"
    dsn = "postgresql+asyncpg://unused"
    try:
        for key_path, reason in (
            (chat_keys, "backup_key_matches_chat_keys"),
            (emergency_keys, "backup_key_matches_emergency_keys"),
            (
                backup_root / "keys" / "backup-keys.json",
                "backup_key_inside_backup_root",
            ),
        ):
            with pytest.raises(KeyCustodyError, match=reason):
                build_backup_runtime(
                    store=fixture.store,
                    projector=projector,
                    backup_root=backup_root,
                    backup_key_path=key_path,
                    postgres_dsn=dsn,
                    chat_keys_ref=chat_keys,
                    emergency_keys_ref=emergency_keys,
                )
        assert not custody_dir.exists()
        assert not backup_root.exists()

        backup_key_path = tmp_path / "runtime-backup-keys" / "backup-keys.json"
        runtime = build_backup_runtime(
            store=fixture.store,
            projector=projector,
            backup_root=backup_root,
            backup_key_path=backup_key_path,
            postgres_dsn=dsn,
            chat_keys_ref=chat_keys,
            emergency_keys_ref=emergency_keys,
        )
        assert isinstance(runtime, BackupRuntime)
        assert runtime.service.backup_cipher.key_path == backup_key_path
        assert backup_key_path.is_file()
        assert runtime.reapplier is not None
        assert runtime.service._lock is runtime.verifier._lock
        assert isinstance(
            runtime.verifier._boundary_verifier, CharacterBoundaryVerifier
        )
    finally:
        fixture.store.close()


def test_restore_valid_backup_returns_transition_ready_report(
    tmp_path: Path,
) -> None:
    fixture = _build_runtime(tmp_path)
    app = _app(uuid4(), runtime=fixture.runtime)
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            created = client.post(BACKUP_PATH, headers={"Origin": ORIGIN})
            assert created.status_code == 200
            backup_id = created.json()["backup_id"]
            response = client.post(
                RESTORE_PATH,
                json={"backup_id": backup_id},
                headers={"Origin": ORIGIN},
            )
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        body = response.json()
        assert set(body) == RESTORE_REPORT_FIELDS
        assert body["backup_id"] == backup_id
        assert body["status"] == "completed"
        assert body["transition_ready"] is True
        assert set(body["checks"]) == RESTORE_CHECK_FIELDS
        assert body["checks"]["manifest_checksum"] == "ok"
        assert body["checks"]["artifact_checksums"] == "ok"
        assert body["checks"]["schema"] == "ok"
        assert body["checks"]["auth_identity"] == "ok"
        assert body["checks"]["revocations"] == "ok"
        assert body["checks"]["key_custody"] == "ok"
        assert body["checks"]["secret_rotation"] == "ok"
        assert body["checks"]["indexes"] == "ok"
        assert body["checks"]["job_state"] == "ok"
        assert body["checks"]["tombstones"] == "ok"
        assert body["checks"]["duplicate_effects"] == "ok"
        assert body["checks"]["redis_rebuild"] == "ok"
        assert body["checks"]["boundary"] == "unconfigured"
        assert body["tombstones_reapplied"] == 0
        assert body["resurrection_blocked"] == 0
        assert body["duplicate_effects_blocked"] == 0
        assert body["unknown_effects"] == 0
        assert body["conflicts"] == 0
        assert body["measured_rpo_seconds"] >= 0.0
        assert body["measured_rto_seconds"] >= 0.0
        assert body["loss_window_seconds"] >= 0.0
        assert body["snapshot_recovery_point_at"] is None
        assert body["regular_backup_recovery_point_at"] is not None
        assert body["failure_reason"] is None
        _assert_no_sensitive_material(response.text, tmp_path)
    finally:
        fixture.store.close()


def test_restore_tampered_artifact_returns_blocked_report_and_status_reflects_failure(
    tmp_path: Path,
) -> None:
    fixture = _build_runtime(tmp_path)
    app = _app(uuid4(), runtime=fixture.runtime)
    try:
        with TestClient(app, base_url=ORIGIN) as client:
            created = client.post(BACKUP_PATH, headers={"Origin": ORIGIN})
            assert created.status_code == 200
            backup_id = created.json()["backup_id"]
            artifact = fixture.backup_root / backup_id / ARTIFACT_POSTGRES_EXPORT
            original = artifact.read_bytes()
            tampered = bytearray(original)
            tampered[-1] ^= 0x01
            artifact.write_bytes(bytes(tampered))

            response = client.post(
                RESTORE_PATH,
                json={"backup_id": backup_id},
                headers={"Origin": ORIGIN},
            )
            assert response.status_code == 200
            assert response.headers["Cache-Control"] == "no-store"
            body = response.json()
            assert set(body) == RESTORE_REPORT_FIELDS
            assert body["status"] == "blocked"
            assert body["transition_ready"] is False
            assert body["failure_reason"] == "artifact_checksum_mismatch"
            assert body["checks"]["artifact_checksums"] == "failed"
            _assert_no_sensitive_material(response.text, tmp_path)

            status = client.get(STATUS_PATH)
            assert status.status_code == 200
            status_body = status.json()
            assert status_body["last_restore"]["backup_id"] == backup_id
            assert status_body["last_restore"]["transition_ready"] is False
            assert status_body["last_restore"]["failure_reason"] == (
                "artifact_checksum_mismatch"
            )
            assert status_body["failures"]
            assert status_body["failures"][-1]["operation"] == "restore"
            assert status_body["failures"][-1]["reason"] == (
                "artifact_checksum_mismatch"
            )
            _assert_no_sensitive_material(status.text, tmp_path)
    finally:
        fixture.store.close()


def test_restore_api_reports_boundary_ok_for_clean_personal_backup(
    tmp_path: Path,
) -> None:
    fixture = _build_runtime(tmp_path, character_boundary=True)
    app = _app(uuid4(), runtime=fixture.runtime)
    try:
        SnapshotProjector(fixture.store).rebuild(_boundary_entities(), now=NOW)
        with TestClient(app, base_url=ORIGIN) as client:
            created = client.post(BACKUP_PATH, headers={"Origin": ORIGIN})
            assert created.status_code == 200
            backup_id = created.json()["backup_id"]
            response = client.post(
                RESTORE_PATH,
                json={"backup_id": backup_id},
                headers={"Origin": ORIGIN},
            )
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        body = response.json()
        assert set(body) == RESTORE_REPORT_FIELDS
        assert body["status"] == "completed"
        assert body["transition_ready"] is True
        assert body["checks"]["boundary"] == "ok"
        assert body["failure_reason"] is None
        _assert_no_sensitive_material(response.text, tmp_path)
    finally:
        fixture.store.close()


def test_restore_api_blocks_boundary_violation_without_leakage(
    tmp_path: Path,
) -> None:
    fixture = _build_runtime(tmp_path, character_boundary=True)
    app = _app(uuid4(), runtime=fixture.runtime)
    try:
        SnapshotProjector(fixture.store).rebuild(
            _boundary_entities(provenance_character_id="char-2"), now=NOW
        )
        with TestClient(app, base_url=ORIGIN) as client:
            created = client.post(BACKUP_PATH, headers={"Origin": ORIGIN})
            assert created.status_code == 200
            backup_id = created.json()["backup_id"]
            SnapshotProjector(fixture.store).rebuild(_boundary_entities(), now=NOW)
            before = fixture.store.read_meta()["last_snapshot_version"]
            response = client.post(
                RESTORE_PATH,
                json={"backup_id": backup_id},
                headers={"Origin": ORIGIN},
            )
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
        body = response.json()
        assert set(body) == RESTORE_REPORT_FIELDS
        assert body["status"] == "blocked"
        assert body["transition_ready"] is False
        assert body["checks"]["boundary"] == "failed"
        assert body["failure_reason"] == "boundary_verification_failed"
        assert fixture.store.read_meta()["last_snapshot_version"] == before
        _assert_no_sensitive_material(response.text, tmp_path)
    finally:
        fixture.store.close()


def test_build_auth_backup_wiring_captures_manifest_and_runs_restore() -> None:
    store = MemoryNormalizedAuthStore()
    manifest_provider, restore_runner = build_auth_backup_wiring(
        _MemoryAuthSource(store)
    )
    manifest = manifest_provider.capture()
    assert isinstance(manifest, AuthBackupManifest)
    assert manifest.schema_version == AUTH_BACKUP_SCHEMA_VERSION
    assert manifest.revocation_high_water == 0
    assert manifest.audit_row_count == 0
    assert manifest.revocation_count == 0
    payload = {
        "schema_version": manifest.schema_version,
        "revocation_high_water": manifest.revocation_high_water,
        "audit_row_count": manifest.audit_row_count,
        "revocation_count": manifest.revocation_count,
        "captured_at": manifest.captured_at.isoformat(),
        "revocations": [],
    }
    result = restore_runner(payload)
    assert getattr(result, "restore_guard_active", None) is False


def test_build_auth_backup_wiring_fails_closed_on_malformed_manifest() -> None:
    store = MemoryNormalizedAuthStore()
    _, restore_runner = build_auth_backup_wiring(_MemoryAuthSource(store))
    with pytest.raises(BackupError, match="auth_restore_invalid"):
        restore_runner({"revocations": "not-a-list"})
    with pytest.raises(BackupError, match="auth_restore_invalid"):
        restore_runner({"revocations": [{"id": 1}]})


def test_build_redis_rebuilder_handles_unconfigured_and_configured_probes() -> None:
    calls: list[str] = []

    async def probe() -> bool:
        calls.append("probe")
        return True

    unconfigured = build_redis_rebuilder(probe, configured=False)
    assert unconfigured.rebuild() is True
    assert calls == []

    configured = build_redis_rebuilder(probe, configured=True)
    assert configured.rebuild() is True
    assert calls == ["probe"]

    async def failing() -> bool:
        raise RuntimeError("redis down")

    assert build_redis_rebuilder(failing, configured=True).rebuild() is False

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    try:
        loop_calls: list[str] = []

        async def loop_probe() -> bool:
            loop_calls.append("probe")
            return True

        rebuilder = build_redis_rebuilder(loop_probe, loop=loop, configured=True)
        assert rebuilder.rebuild() is True
        assert loop_calls == ["probe"]
    finally:
        loop.call_soon_threadsafe(loop.stop)
        thread.join(timeout=5.0)
        loop.close()
