"""Encrypted backup, restore verification and tombstone tests (Issue #40)."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import stat
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, insert

from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.auth_restore import AuthBackupManifest
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.emergency import (
    ALLOWED_ASSET_KINDS,
    ARTIFACT_ASSETS,
    ARTIFACT_CONFIG_EXPORT,
    ARTIFACT_EMERGENCY_SQLITE,
    ARTIFACT_MANIFEST,
    ARTIFACT_POSTGRES_EXPORT,
    ARTIFACT_TOMBSTONES,
    AUTH_BACKUP_SCHEMA_VERSION,
    BACKUP_ARTIFACT_NAMES,
    BACKUP_KIND_REGULAR,
    REGULAR_BACKUP_SCOPE,
    SNAPSHOT_SCOPE,
    ArtifactRef,
    AssetEntry,
    BackupConflictError,
    BackupError,
    BackupIntegrityError,
    BackupManifest,
    BackupPolicy,
    BackupService,
    CallableRedisRebuilder,
    CorruptionDetected,
    DictConfigExportProvider,
    EmergencyCipher,
    EmergencyError,
    EmergencyJournal,
    EmergencyStore,
    KeyCustodyError,
    KeyMismatchError,
    PermissionDeniedError,
    ReceiptState,
    RestoreVerifier,
    SchemaMismatchError,
    SnapshotEntity,
    SnapshotProjector,
    SqlAlchemyIndexVerifier,
    SqlAlchemyJobStateProvider,
    SqlAlchemyPostgresExporter,
    SqlAlchemyTombstoneSink,
    StaticAssetManifestProvider,
    TombstoneApplyResult,
    TombstoneReapplier,
    TombstoneRecord,
    TombstoneReport,
    UnsafeFilesystemError,
    to_iso,
)
from pda_persistence.schema import (
    conversation,
    deletion_tombstone,
    job,
    outbox,
    owner,
    persona,
)

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)


class SequenceClock:
    def __init__(self, *values: datetime) -> None:
        self._values = list(values)

    def __call__(self) -> datetime:
        if not self._values:
            return NOW
        return self._values.pop(0)


class FakePostgresExport:
    def __init__(self, data: bytes = b'{"logical":true}') -> None:
        self.data = data

    def export_logical(self) -> bytes:
        return self.data


class FakeConfigExport:
    def __init__(self, payload: Mapping[str, Any] | None = None) -> None:
        self.payload: dict[str, Any] = (
            {"secret_generation": 3, "server": {"timezone": "UTC"}}
            if payload is None
            else dict(payload)
        )

    def export_config(self) -> Mapping[str, Any]:
        return dict(self.payload)


class FakeAssetManifest:
    def __init__(self, entries: list[AssetEntry] | None = None) -> None:
        self.entries = (
            [
                AssetEntry(
                    asset_id="live2d-main",
                    kind="live2d_model",
                    sha256="a" * 64,
                    size_bytes=1234,
                )
            ]
            if entries is None
            else list(entries)
        )

    def list_assets(self) -> list[AssetEntry]:
        return list(self.entries)


class FakeAuthManifest:
    def __init__(self, schema_version: int = AUTH_BACKUP_SCHEMA_VERSION) -> None:
        self.schema_version = schema_version
        self.calls = 0

    def capture(self) -> AuthBackupManifest:
        self.calls += 1
        return AuthBackupManifest(
            revocation_high_water=0,
            audit_row_count=0,
            schema_version=self.schema_version,
            captured_at=NOW,
            revocations=[],
            revocation_count=0,
        )


class FakeTombstoneSink:
    def __init__(
        self,
        *,
        existing: frozenset[tuple[str, str]] = frozenset(),
        present: frozenset[tuple[str, str]] = frozenset(),
        result: TombstoneApplyResult | Any = "applied",
    ) -> None:
        self.existing = existing
        self.present = set(present)
        self.result = result
        self.apply_calls: list[TombstoneRecord] = []
        self.applied: list[TombstoneRecord] = []

    def existing_tombstones(self) -> frozenset[tuple[str, str]]:
        return self.existing

    def entity_present(self, entity_type: str, entity_id: str) -> bool:
        return (entity_type, entity_id) in self.present

    def apply_tombstone(self, record: TombstoneRecord) -> TombstoneApplyResult:
        self.apply_calls.append(record)
        if callable(self.result):
            outcome = self.result(record)
        else:
            outcome = self.result
        if outcome == "applied":
            self.applied.append(record)
            self.existing = self.existing | {(record.entity_type, record.entity_id)}
            self.present.discard((record.entity_type, record.entity_id))
        return cast(TombstoneApplyResult, outcome)


class FakeJobState:
    def __init__(
        self,
        summary: Mapping[str, int] | None = None,
        *,
        blocked: int = 0,
    ) -> None:
        self.summary = (
            {"pending": 1, "completed": 2} if summary is None else dict(summary)
        )
        self.blocked = blocked
        self.block_calls = 0

    def summarize(self) -> Mapping[str, int]:
        return dict(self.summary)

    def block_completed(self) -> int:
        self.block_calls += 1
        return self.blocked


class FakeIndexVerifier:
    def __init__(self, result: bool = True) -> None:
        self.result = result
        self.calls = 0

    def verify(self) -> bool:
        self.calls += 1
        return self.result


class FakeRedisRebuilder:
    def __init__(self, result: bool = True) -> None:
        self.result = result
        self.calls = 0

    def rebuild(self) -> bool:
        self.calls += 1
        return self.result


class FakeOffsiteSink:
    def __init__(self, *, result: bool = True, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.uploads: list[tuple[str, Path]] = []

    def upload(self, backup_id: str, backup_dir: Path) -> bool:
        self.uploads.append((backup_id, backup_dir))
        if self.error is not None:
            raise self.error
        return self.result


class FakeBoundaryVerifier:
    def __init__(self, *, result: bool = True, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[tuple[BackupManifest, object]] = []

    def verify(self, manifest: BackupManifest, restored_meta: object) -> bool:
        self.calls.append((manifest, restored_meta))
        if self.error is not None:
            raise self.error
        return self.result


class FakeReceiptTarget:
    def __init__(self, states: Mapping[str, ReceiptState] | None = None) -> None:
        self.states = dict(states or {})
        self.calls: list[str] = []

    def receipt_state(self, entry: Any) -> ReceiptState:
        self.calls.append(str(entry.operation_id))
        return self.states.get(str(entry.operation_id), "not_started")


class FakeAuthRunner:
    def __init__(
        self, *, guard_active: bool = False, error: Exception | None = None
    ) -> None:
        self.guard_active = guard_active
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def __call__(self, auth_manifest: dict[str, Any]) -> object:
        self.calls.append(dict(auth_manifest))
        if self.error is not None:
            raise self.error
        return SimpleNamespace(restore_guard_active=self.guard_active)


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
    offsite: FakeOffsiteSink = field(default_factory=FakeOffsiteSink)
    target: FakeReceiptTarget = field(default_factory=FakeReceiptTarget)
    auth_runner: FakeAuthRunner = field(default_factory=FakeAuthRunner)


def make_cipher(tmp_path: Path, name: str = "emergency-keys.json") -> EmergencyCipher:
    return EmergencyCipher.open(
        tmp_path / name,
        1,
        create_if_missing=True,
    )


def make_store(tmp_path: Path, cipher: EmergencyCipher | None = None) -> EmergencyStore:
    return EmergencyStore(
        tmp_path / "state" / "emergency.sqlite",
        cipher or make_cipher(tmp_path),
        writer_id="writer-1",
        min_free_bytes=0,
    )


def make_service(
    tmp_path: Path,
    store: EmergencyStore,
    backup_cipher: EmergencyCipher,
    providers: Providers | None = None,
    *,
    backup_root: Path | None = None,
    policy: BackupPolicy | None = None,
    offsite_sink: FakeOffsiteSink | None = None,
    tombstone_sink: FakeTombstoneSink | None = None,
    chat_keys_ref: Path | None = None,
    emergency_keys_ref: Path | None = None,
    operation_lock: threading.Lock | None = None,
) -> tuple[BackupService, Providers]:
    active = providers or Providers()
    service = BackupService(
        store,
        backup_cipher,
        backup_root or tmp_path / "backups",
        chat_keys_ref=chat_keys_ref or tmp_path / "chat-keys.json",
        emergency_keys_ref=emergency_keys_ref or store.cipher.key_path,
        postgres_export=active.postgres,
        config_export=active.config,
        asset_manifest=active.assets,
        auth_manifest=active.auth,
        job_state=active.jobs,
        policy=policy,
        offsite_sink=offsite_sink or active.offsite,
        tombstone_sink=tombstone_sink or active.tombstones,
        operation_lock=operation_lock,
    )
    return service, active


def make_verifier(
    tmp_path: Path,
    store: EmergencyStore,
    backup_cipher: EmergencyCipher,
    providers: Providers,
    *,
    backup_root: Path | None = None,
    policy: BackupPolicy | None = None,
    boundary_verifier: FakeBoundaryVerifier | None = None,
    clock: Any = None,
    target: FakeReceiptTarget | None = None,
    auth_runner: FakeAuthRunner | None = None,
    tombstone_sink: FakeTombstoneSink | None = None,
    job_state: FakeJobState | None = None,
    index_verifier: FakeIndexVerifier | None = None,
    redis_rebuilder: FakeRedisRebuilder | None = None,
    operation_lock: threading.Lock | None = None,
) -> RestoreVerifier:
    return RestoreVerifier(
        store,
        backup_cipher,
        backup_root or tmp_path / "backups",
        auth_restore_runner=auth_runner or providers.auth_runner,
        tombstone_sink=tombstone_sink or providers.tombstones,
        job_state=job_state or providers.jobs,
        index_verifier=index_verifier or providers.indexes,
        redis_rebuilder=redis_rebuilder or providers.redis,
        target=target if target is not None else providers.target,
        boundary_verifier=boundary_verifier,
        policy=policy,
        clock=clock,
        operation_lock=operation_lock,
    )


def create_backup(
    tmp_path: Path,
    *,
    now: datetime = NOW,
    policy: BackupPolicy | None = None,
    providers: Providers | None = None,
    backup_cipher: EmergencyCipher | None = None,
    offsite_sink: FakeOffsiteSink | None = None,
    tombstone_sink: FakeTombstoneSink | None = None,
    backup_root: Path | None = None,
) -> tuple[BackupService, EmergencyStore, EmergencyCipher, Providers, Any]:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    backup_cipher = backup_cipher or EmergencyCipher(
        tmp_path / "backup-keys.json", 1, create_if_missing=True
    )
    service, active = make_service(
        tmp_path,
        store,
        backup_cipher,
        providers,
        backup_root=backup_root,
        policy=policy,
        offsite_sink=offsite_sink,
        tombstone_sink=tombstone_sink,
    )
    result = service.create_backup("owner-1", now=now)
    return service, store, backup_cipher, active, result


def _set_private(path: Path) -> None:
    if os.name != "nt":
        os.chmod(path, 0o600)


# ---------------------------------------------------------------------------
# 1. WAL-only store backup/restore
# ---------------------------------------------------------------------------


def test_store_backup_to_and_restore_from_include_wal_only_changes(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    try:
        with store.write_transaction() as conn:
            conn.execute(
                "INSERT INTO snapshot_dirty(entity_type, entity_id, marked_at) "
                "VALUES ('memory', 'm-wal', ?)",
                (to_iso(NOW),),
            )
        store.update_meta(mode="recovering", last_snapshot_version=4)
        wal_path = Path(f"{store.db_path}-wal")
        assert wal_path.is_file()
        assert wal_path.stat().st_size > 0

        dest = tmp_path / "backup" / "emergency.sqlite"
        result = store.backup_to(dest)
        assert result == dest
        assert dest.is_file()
        assert not Path(f"{dest}-wal").exists()
        if os.name != "nt":
            assert stat.S_IMODE(dest.stat().st_mode) == 0o600

        conn = sqlite3.connect(str(dest), autocommit=True)
        try:
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM snapshot_dirty WHERE entity_id = 'm-wal'"
                ).fetchone()[0]
                == 1
            )
            assert (
                conn.execute("SELECT mode FROM emergency_meta WHERE id = 1").fetchone()[
                    0
                ]
                == "recovering"
            )
        finally:
            conn.close()

        # Mutate the live store after the backup.
        with store.write_transaction() as conn:
            conn.execute("DELETE FROM snapshot_dirty")
        store.update_meta(mode="blocked", last_snapshot_version=9)

        restored = store.restore_from(dest)
        assert restored["mode"] == "recovering"
        assert restored["last_snapshot_version"] == 4
        with store.read_connection() as conn:
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM snapshot_dirty WHERE entity_id = 'm-wal'"
                ).fetchone()[0]
                == 1
            )
    finally:
        store.close()


def test_store_backup_and_restore_validate_paths_and_source(tmp_path: Path) -> None:
    store = make_store(tmp_path)
    try:
        with pytest.raises(UnsafeFilesystemError):
            store.backup_to(store.db_path)
        directory = tmp_path / "backup-dir"
        directory.mkdir()
        with pytest.raises(UnsafeFilesystemError):
            store.backup_to(directory)
        with pytest.raises(CorruptionDetected):
            store.restore_from(tmp_path / "missing.sqlite")

        dest = tmp_path / "backup" / "emergency.sqlite"
        store.backup_to(dest)

        corrupted_schema = tmp_path / "backup" / "schema.sqlite"
        store.backup_to(corrupted_schema)
        conn = sqlite3.connect(str(corrupted_schema), autocommit=True)
        try:
            conn.execute("UPDATE emergency_meta SET schema_version = 2 WHERE id = 1")
        finally:
            conn.close()
        _set_private(corrupted_schema)
        with pytest.raises(SchemaMismatchError):
            store.restore_from(corrupted_schema)

        wrong_key = tmp_path / "backup" / "key.sqlite"
        store.backup_to(wrong_key)
        conn = sqlite3.connect(str(wrong_key), autocommit=True)
        try:
            conn.execute(
                "UPDATE emergency_meta SET key_id = 'sha256:wrong' WHERE id = 1"
            )
        finally:
            conn.close()
        _set_private(wrong_key)
        with pytest.raises(KeyMismatchError):
            store.restore_from(wrong_key)

        corrupt = tmp_path / "backup" / "corrupt.sqlite"
        corrupt.write_bytes(b"not a sqlite database")
        with pytest.raises(CorruptionDetected):
            store.restore_from(corrupt)

        if os.name != "nt":
            link = tmp_path / "backup" / "link.sqlite"
            link.symlink_to(dest)
            with pytest.raises(PermissionDeniedError):
                store.restore_from(link)
            with pytest.raises(PermissionDeniedError):
                store.backup_to(link)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 2. Tamper / checksum failure
# ---------------------------------------------------------------------------


def test_restore_rejects_tampered_artifacts_before_touching_live_store(
    tmp_path: Path,
) -> None:
    _, store, backup_cipher, providers, result = create_backup(tmp_path)
    try:
        backup_dir = result.backup_dir
        live_marker = store.update_meta(mode="blocked", last_snapshot_version=9)

        artifact = backup_dir / ARTIFACT_POSTGRES_EXPORT
        original = artifact.read_bytes()
        tampered = bytearray(original)
        tampered[-1] ^= 0x01
        artifact.write_bytes(bytes(tampered))
        verifier = make_verifier(tmp_path, store, backup_cipher, providers)
        with pytest.raises(BackupIntegrityError):
            verifier.verify_and_restore(
                result.backup_id, owner_id="owner-1", trace_id="trace-1", now=NOW
            )
        assert store.read_meta()["mode"] == live_marker["mode"]
        assert store.read_meta()["last_snapshot_version"] == 9

        artifact.write_bytes(original)
        manifest_path = backup_dir / ARTIFACT_MANIFEST
        manifest_bytes = manifest_path.read_bytes()
        manifest_tampered = bytearray(manifest_bytes)
        manifest_tampered[-1] ^= 0x01
        manifest_path.write_bytes(bytes(manifest_tampered))
        with pytest.raises(BackupIntegrityError):
            verifier.verify_and_restore(
                result.backup_id, owner_id="owner-1", trace_id="trace-1", now=NOW
            )
        assert store.read_meta()["mode"] == live_marker["mode"]
        manifest_path.write_bytes(manifest_bytes)

        assets_path = backup_dir / ARTIFACT_ASSETS
        assets_bytes = assets_path.read_bytes()
        assets_tampered = bytearray(assets_bytes)
        assets_tampered[0] ^= 0x01
        assets_path.write_bytes(bytes(assets_tampered))
        with pytest.raises(BackupIntegrityError):
            verifier.verify_and_restore(
                result.backup_id, owner_id="owner-1", trace_id="trace-1", now=NOW
            )
        assert store.read_meta()["mode"] == live_marker["mode"]
        assets_path.write_bytes(assets_bytes)
    finally:
        store.close()


def test_restore_rejects_non_json_pg_export_artifact(tmp_path: Path) -> None:
    _, store, backup_cipher, providers, backup = create_backup(
        tmp_path,
        providers=Providers(postgres=FakePostgresExport(b"not-json")),
    )
    try:
        verifier = make_verifier(tmp_path, store, backup_cipher, providers)
        with pytest.raises(BackupIntegrityError) as info:
            verifier.verify_and_restore(
                backup.backup_id,
                owner_id="owner-1",
                trace_id="trace-1",
                now=NOW,
            )
        assert str(info.value) == "pg_export_invalid"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 3. Separate key custody and key rotation
# ---------------------------------------------------------------------------


def test_key_custody_and_key_rotation_restore_old_and_new_backups(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    providers = Providers()
    root = tmp_path / "backups"
    root.mkdir()
    try:
        backup_cipher = EmergencyCipher(
            tmp_path / "backup-keys.json", 1, create_if_missing=True
        )
        with pytest.raises(KeyCustodyError):
            make_service(
                tmp_path,
                store,
                backup_cipher,
                providers,
                chat_keys_ref=backup_cipher.key_path,
            )
        with pytest.raises(KeyCustodyError):
            make_service(
                tmp_path,
                store,
                backup_cipher,
                providers,
                emergency_keys_ref=backup_cipher.key_path,
            )
        inside_cipher = EmergencyCipher(
            root / "inside-keys.json", 1, create_if_missing=True
        )
        with pytest.raises(KeyCustodyError):
            make_service(tmp_path, store, inside_cipher, providers)

        service, active = make_service(tmp_path, store, backup_cipher, providers)
        first = service.create_backup("owner-1", now=NOW)
        old_key_id = backup_cipher.key_id
        rotated = service.rotate_key(2)
        assert rotated.key_version == 2
        assert rotated.key_id != old_key_id
        key_ring = json.loads(backup_cipher.key_path.read_bytes())
        assert set(key_ring) == {"1", "2"}
        if os.name != "nt":
            assert stat.S_IMODE(backup_cipher.key_path.stat().st_mode) == 0o600
        with pytest.raises(BackupConflictError):
            service.rotate_key(2)
        with pytest.raises(BackupConflictError):
            service.rotate_key(1)

        second = service.create_backup("owner-1", now=NOW + timedelta(seconds=1))
        assert first.manifest.backup_key_version == 1
        assert second.manifest.backup_key_version == 2

        for created in (first, second):
            verifier = make_verifier(tmp_path, store, service.backup_cipher, active)
            report = verifier.verify_and_restore(
                created.backup_id,
                owner_id="owner-1",
                trace_id="trace-1",
                now=NOW + timedelta(seconds=2),
            )
            assert report.transition_ready is True
            assert report.checks["boundary"] == "unconfigured"
            assert report.manifest is not None
            assert report.manifest.backup_key_version == (
                created.manifest.backup_key_version
            )
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 4. Retention pruning and offsite failure handling
# ---------------------------------------------------------------------------


def test_retention_pruning_and_offsite_failure_keep_local_backup(
    tmp_path: Path,
) -> None:
    policy = BackupPolicy(
        retention_count=2,
        retention_days=30,
        offsite_enabled=True,
        offsite_ref="offsite-1",
    )
    offsite = FakeOffsiteSink(result=False)
    _, store, backup_cipher, providers, first = create_backup(
        tmp_path, now=NOW, policy=policy, offsite_sink=offsite
    )
    try:
        service = make_service(
            tmp_path,
            store,
            backup_cipher,
            providers,
            policy=policy,
            offsite_sink=offsite,
        )[0]
        second = service.create_backup("owner-1", now=NOW + timedelta(seconds=1))
        third = service.create_backup("owner-1", now=NOW + timedelta(seconds=2))

        assert first.backup_id in third.pruned_backup_ids
        assert second.backup_id not in third.pruned_backup_ids
        remaining = sorted(
            path.name for path in service.backup_root.iterdir() if path.is_dir()
        )
        assert remaining == sorted([second.backup_id, third.backup_id])
        assert third.offsite_status == "failed"
        assert third.backup_dir.is_dir()
        assert len(offsite.uploads) == 3

        status = service.status()
        assert status.last_backup_id == third.backup_id
        assert status.last_backup_offsite_status == "failed"
        assert status.last_backup_artifact_count == len(BACKUP_ARTIFACT_NAMES)
        assert any(
            failure.operation == "backup_offsite"
            and failure.reason == "offsite_upload_failed"
            for failure in status.failures
        )
        assert len(status.failures) <= 10
        last_text = (service.backup_root / "last.json").read_text(encoding="utf-8")
        assert str(tmp_path) not in last_text
        assert str(service.backup_root) not in last_text
        assert backup_cipher.key_id not in last_text
    finally:
        store.close()


def test_offsite_success_and_age_based_retention(tmp_path: Path) -> None:
    policy = BackupPolicy(
        retention_count=10,
        retention_days=1,
        offsite_enabled=True,
        offsite_ref="offsite-1",
    )
    offsite = FakeOffsiteSink(result=True)
    _, store, backup_cipher, providers, first = create_backup(
        tmp_path, now=NOW, policy=policy, offsite_sink=offsite
    )
    try:
        service = make_service(
            tmp_path,
            store,
            backup_cipher,
            providers,
            policy=policy,
            offsite_sink=offsite,
        )[0]
        later = NOW + timedelta(days=3)
        second = service.create_backup("owner-1", now=later)
        assert first.backup_id in second.pruned_backup_ids
        assert second.offsite_status == "uploaded"
        assert offsite.uploads[-1][0] == second.backup_id
        assert not first.backup_dir.exists()
        assert second.backup_dir.is_dir()
        status = service.status()
        assert status.last_backup_offsite_status == "uploaded"
        view = status.policy
        assert view.post_retention_policy.offsite_enabled is True
        assert view.post_retention_policy.external_provider_copies_removed is False
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 5. Tombstone re-application and conflict preservation
# ---------------------------------------------------------------------------


def test_tombstone_reapplier_blocks_resurrection_without_overwriting_conflicts(
    tmp_path: Path,
) -> None:
    records = [
        TombstoneRecord("memory", "m-present", 2, to_iso(NOW)),
        TombstoneRecord("memory", "m-resurrected", 3, to_iso(NOW)),
        TombstoneRecord("memory", "m-conflict", 4, to_iso(NOW)),
        TombstoneRecord("memory", "m-unsupported", 5, to_iso(NOW)),
        TombstoneRecord("memory", "m-applied", 6, to_iso(NOW)),
    ]

    def result(record: TombstoneRecord) -> str:
        if record.entity_id == "m-conflict":
            return "conflict"
        if record.entity_id == "m-unsupported":
            return "skipped_unsupported"
        return "applied"

    sink = FakeTombstoneSink(
        existing=frozenset({("memory", "m-present")}),
        present=frozenset(
            {
                ("memory", "m-resurrected"),
                ("memory", "m-conflict"),
            }
        ),
        result=result,
    )
    report = TombstoneReapplier(sink).reapply(records)
    assert report == TombstoneReport(
        applied=2,
        present=1,
        conflict=1,
        resurrection_blocked=1,
        skipped_unsupported=1,
    )
    assert [record.entity_id for record in sink.apply_calls] == [
        "m-resurrected",
        "m-conflict",
        "m-unsupported",
        "m-applied",
    ]
    assert [record.entity_id for record in sink.applied] == [
        "m-resurrected",
        "m-applied",
    ]

    # End-to-end: the backup captures a tombstone from the emergency snapshot.
    e2e_dir = tmp_path / "e2e-tombstone"
    e2e_dir.mkdir()
    cipher = make_cipher(e2e_dir)
    store = make_store(e2e_dir, cipher)
    providers = Providers(tombstones=FakeTombstoneSink())
    try:
        projector = SnapshotProjector(store)
        projector.rebuild(
            [
                SnapshotEntity(
                    entity_type="memory",
                    entity_id="m-1",
                    payload={},
                    entity_version=2,
                    tombstone=True,
                )
            ],
            now=NOW,
        )
        backup_cipher = EmergencyCipher(
            e2e_dir / "backup-keys.json", 1, create_if_missing=True
        )
        service, active = make_service(e2e_dir, store, backup_cipher, providers)
        backup = service.create_backup("owner-1", now=NOW)
        assert backup.manifest.tombstone_count == 1
        assert len(backup.manifest.tombstone_digest) == 64

        applied_sink = FakeTombstoneSink(
            present=frozenset({("memory", "m-1")}),
            result="applied",
        )
        verifier = make_verifier(
            e2e_dir,
            store,
            backup_cipher,
            active,
            tombstone_sink=applied_sink,
        )
        report = verifier.verify_and_restore(
            backup.backup_id,
            owner_id="owner-1",
            trace_id="trace-1",
            now=NOW + timedelta(seconds=5),
        )
        assert report.transition_ready is True
        assert report.tombstone_report.applied == 1
        assert report.tombstone_report.resurrection_blocked == 1
        assert report.tombstone_report.conflict == 0
        assert [record.entity_id for record in applied_sink.applied] == ["m-1"]

        conflict_sink = FakeTombstoneSink(result="conflict")
        verifier = make_verifier(
            e2e_dir,
            store,
            backup_cipher,
            active,
            tombstone_sink=conflict_sink,
        )
        report = verifier.verify_and_restore(
            backup.backup_id,
            owner_id="owner-1",
            trace_id="trace-2",
            now=NOW + timedelta(seconds=10),
        )
        assert report.transition_ready is False
        assert report.tombstone_report.conflict == 1
        assert report.conflict_count == 1
        assert report.checks["tombstones"] == "failed"
        assert report.failure_reason == "tombstone_conflict"
        assert len(conflict_sink.apply_calls) == 1
        assert conflict_sink.applied == []
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 6. Duplicate external-effect and unknown-effect handling
# ---------------------------------------------------------------------------


def _make_journal_store(tmp_path: Path) -> tuple[EmergencyStore, EmergencyCipher]:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    fence = store.claim_epoch("writer-1")
    journal = EmergencyJournal(store, owner_id="owner-1")
    journal.append(
        fence=fence,
        operation_id="op-completed",
        entity_type="job",
        entity_id="job-1",
        action="ack",
        expected_version=0,
        trace_id="trace-1",
        now=NOW,
    )
    journal.append(
        fence=fence,
        operation_id="op-unknown",
        entity_type="job",
        entity_id="job-2",
        action="receipt",
        expected_version=0,
        trace_id="trace-1",
        now=NOW,
    )
    return store, cipher


def test_completed_external_effects_are_not_rerun_and_unknown_effects_block(
    tmp_path: Path,
) -> None:
    store, _cipher = _make_journal_store(tmp_path)
    try:
        backup_cipher = EmergencyCipher(
            tmp_path / "backup-keys.json", 1, create_if_missing=True
        )
        providers = Providers()
        service, active = make_service(tmp_path, store, backup_cipher, providers)
        backup = service.create_backup("owner-1", now=NOW)
        assert backup.manifest.journal_sequence == 2

        completed_target = FakeReceiptTarget(
            {
                "op-completed": "completed",
                "op-unknown": "completed",
            }
        )
        providers.jobs = FakeJobState(blocked=2)
        verifier = make_verifier(
            tmp_path,
            store,
            backup_cipher,
            active,
            target=completed_target,
        )
        report = verifier.verify_and_restore(
            backup.backup_id,
            owner_id="owner-1",
            trace_id="trace-1",
            now=NOW + timedelta(seconds=5),
        )
        assert report.transition_ready is True
        assert report.checks["effects"] == "ok"
        assert report.unknown_effect_count == 0
        assert report.blocked_completed_effects == 2
        assert sorted(completed_target.calls) == ["op-completed", "op-unknown"]
        assert not hasattr(completed_target, "record_receipt")

        unknown_target = FakeReceiptTarget(
            {
                "op-completed": "completed",
                "op-unknown": "unknown",
            }
        )
        verifier = make_verifier(
            tmp_path,
            store,
            backup_cipher,
            active,
            target=unknown_target,
        )
        report = verifier.verify_and_restore(
            backup.backup_id,
            owner_id="owner-1",
            trace_id="trace-2",
            now=NOW + timedelta(seconds=10),
        )
        assert report.transition_ready is False
        assert report.unknown_effect_count == 1
        assert report.unknown_effects[0].operation_id == "op-unknown"
        assert report.checks["effects"] == "failed"
        assert report.failure_reason == "unknown_effects"

        # No target means receipt state cannot be proven: fail closed.
        verifier = RestoreVerifier(
            store,
            backup_cipher,
            tmp_path / "backups",
            auth_restore_runner=active.auth_runner,
            tombstone_sink=active.tombstones,
            job_state=active.jobs,
            index_verifier=active.indexes,
            redis_rebuilder=active.redis,
            target=None,
            boundary_verifier=None,
        )
        report = verifier.verify_and_restore(
            backup.backup_id,
            owner_id="owner-1",
            trace_id="trace-3",
            now=NOW + timedelta(seconds=15),
        )
        assert report.transition_ready is False
        assert report.unknown_effect_count == 2
        assert report.checks["effects"] == "failed"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 7. Every check failure gates transition_ready and the #55 boundary hook
# ---------------------------------------------------------------------------


def test_restore_check_failures_gate_transition_ready_and_boundary_hook(
    tmp_path: Path,
) -> None:
    _, store, backup_cipher, providers, backup = create_backup(tmp_path)
    try:

        def run(
            *,
            auth_runner: FakeAuthRunner | None = None,
            expected_secret_generation: int | None = None,
            index_verifier: FakeIndexVerifier | None = None,
            job_state: FakeJobState | None = None,
            redis_rebuilder: FakeRedisRebuilder | None = None,
            boundary_verifier: FakeBoundaryVerifier | None = None,
        ) -> Any:
            verifier = make_verifier(
                tmp_path,
                store,
                backup_cipher,
                providers,
                auth_runner=auth_runner,
                index_verifier=index_verifier,
                job_state=job_state,
                redis_rebuilder=redis_rebuilder,
                boundary_verifier=boundary_verifier,
            )
            return verifier.verify_and_restore(
                backup.backup_id,
                owner_id="owner-1",
                trace_id="trace-1",
                expected_secret_generation=expected_secret_generation,
                now=NOW + timedelta(seconds=10),
            )

        baseline = run()
        assert baseline.transition_ready is True
        assert baseline.checks["boundary"] == "unconfigured"
        assert baseline.failure_reason is None

        auth_guard = run(auth_runner=FakeAuthRunner(guard_active=True))
        assert auth_guard.transition_ready is False
        assert auth_guard.auth_restore_guard_active is True
        assert auth_guard.checks["auth"] == "failed"
        assert auth_guard.failure_reason == "restore_guard_active"

        auth_error = run(
            auth_runner=FakeAuthRunner(error=RuntimeError("auth store down"))
        )
        assert auth_error.transition_ready is False
        assert auth_error.checks["auth"] == "failed"

        config_mismatch = run(expected_secret_generation=999)
        assert config_mismatch.transition_ready is False
        assert config_mismatch.checks["config"] == "failed"
        assert config_mismatch.failure_reason == "secret_generation_mismatch"

        index_failure = run(index_verifier=FakeIndexVerifier(result=False))
        assert index_failure.transition_ready is False
        assert index_failure.checks["indexes"] == "failed"

        job_failure_state = FakeJobState({"pending": 9})
        job_failure = run(job_state=job_failure_state)
        assert job_failure.transition_ready is False
        assert job_failure.checks["jobs"] == "failed"
        assert job_failure.failure_reason == "job_state_mismatch"
        assert job_failure_state.block_calls == 1

        redis_failure = run(redis_rebuilder=FakeRedisRebuilder(result=False))
        assert redis_failure.transition_ready is False
        assert redis_failure.checks["redis"] == "failed"
        assert redis_failure.failure_reason == "redis_rebuild_failed"

        boundary_failure = run(boundary_verifier=FakeBoundaryVerifier(result=False))
        assert boundary_failure.transition_ready is False
        assert boundary_failure.checks["boundary"] == "failed"
        assert boundary_failure.failure_reason == "boundary_verification_failed"

        boundary_error = run(
            boundary_verifier=FakeBoundaryVerifier(error=RuntimeError("boom"))
        )
        assert boundary_error.transition_ready is False
        assert boundary_error.checks["boundary"] == "failed"

        boundary_ok = FakeBoundaryVerifier(result=True)
        boundary_success = run(boundary_verifier=boundary_ok)
        assert boundary_success.transition_ready is True
        assert boundary_success.checks["boundary"] == "ok"
        assert len(boundary_ok.calls) == 1
        assert boundary_ok.calls[0][0].backup_id == backup.backup_id

        status = make_service(tmp_path, store, backup_cipher, providers)[0].status()
        assert status.last_restore_backup_id == backup.backup_id
        assert status.last_restore_transition_ready is True
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 8. Policy view, Redis exclusion and RPO/RTO/loss window
# ---------------------------------------------------------------------------


def test_policy_view_redis_excluded_and_rpo_rto_loss_window(tmp_path: Path) -> None:
    policy = BackupPolicy(
        retention_count=3,
        retention_days=10,
        rpo_target_seconds=1000,
        rto_target_seconds=200,
        max_artifact_bytes=1_000_000,
        offsite_enabled=False,
    )
    view = policy.to_view()
    assert view.snapshot_scope == SNAPSHOT_SCOPE
    assert view.snapshot_scope != view.regular_backup_scope
    assert view.regular_backup_scope == REGULAR_BACKUP_SCOPE
    assert REGULAR_BACKUP_SCOPE == (
        "postgres_logical",
        "emergency_sqlite_consistent",
        "config_encrypted",
        "asset_manifest",
        "checksums",
    )
    assert view.redis_backed_up is False
    assert "redis" not in view.regular_backup_scope
    assert "redis" not in view.snapshot_scope
    assert view.rpo_target_seconds == 1000
    assert view.rto_target_seconds == 200
    assert view.restore_limits.max_artifact_bytes == 1_000_000
    assert view.restore_limits["max_artifact_bytes"] == 1_000_000
    assert view.post_retention_policy.tombstone_reapply is True
    assert view.post_retention_policy.backup_retention_days == 10
    assert view.post_retention_policy.backup_retention_count == 3
    assert view.post_retention_policy.offsite_enabled is False
    assert view.post_retention_policy.external_provider_copies_removed is False

    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    try:
        store.update_meta(
            last_snapshot_version=2,
            last_snapshot_at=to_iso(NOW - timedelta(seconds=60)),
        )
        backup_cipher = EmergencyCipher(
            tmp_path / "backup-keys.json", 1, create_if_missing=True
        )
        providers = Providers()
        service, active = make_service(
            tmp_path,
            store,
            backup_cipher,
            providers,
            policy=policy,
        )
        backup = service.create_backup("owner-1", now=NOW)
        manifest = backup.manifest
        assert manifest.kind == BACKUP_KIND_REGULAR
        assert set(manifest.artifacts) == set(BACKUP_ARTIFACT_NAMES)
        assert not any("redis" in name.lower() for name in manifest.artifacts)
        assert manifest.snapshot_version == 2
        assert manifest.snapshot_at == to_iso(NOW - timedelta(seconds=60))
        assert manifest.asset_count == 1
        assert manifest.secret_generation == 3
        assert manifest.job_counts == {"pending": 1, "completed": 2}
        assert manifest.artifacts[ARTIFACT_ASSETS].sha256 == (
            manifest.asset_manifest_sha256
        )
        assert isinstance(manifest.artifacts[ARTIFACT_EMERGENCY_SQLITE], ArtifactRef)

        clock = SequenceClock(
            NOW + timedelta(seconds=120),
            NOW + timedelta(seconds=150),
        )
        verifier = make_verifier(
            tmp_path,
            store,
            backup_cipher,
            active,
            policy=policy,
            clock=clock,
        )
        report = verifier.verify_and_restore(
            backup.backup_id,
            owner_id="owner-1",
            trace_id="trace-1",
        )
        assert report.transition_ready is True
        assert report.snapshot_recovery_point_at == to_iso(NOW - timedelta(seconds=60))
        assert report.regular_backup_recovery_point_at == to_iso(NOW)
        assert report.measured_rpo_seconds == 150.0
        assert report.measured_rto_seconds == 30.0
        assert report.loss_window_seconds == 120.0
        assert active.redis.calls == 1
        assert report.started_at == NOW + timedelta(seconds=120)
        assert report.completed_at == NOW + timedelta(seconds=150)

        status = service.status()
        assert status.policy.redis_backed_up is False
        assert status.last_restore_measured_rpo_seconds == 150.0
        assert status.last_restore_measured_rto_seconds == 30.0
        assert status.last_restore_loss_window_seconds == 120.0
        assert status.last_restore_snapshot_recovery_point_at == to_iso(
            NOW - timedelta(seconds=60)
        )
        assert status.last_restore_regular_backup_recovery_point_at == to_iso(NOW)
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Export validation: forbidden secrets and asset manifest rules
# ---------------------------------------------------------------------------


def test_config_and_asset_exports_reject_secrets_and_traversal(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    try:
        backup_cipher = EmergencyCipher(
            tmp_path / "backup-keys.json", 1, create_if_missing=True
        )
        secret_config = Providers(
            config=FakeConfigExport({"secret_generation": 1, "api_key": "raw"})
        )
        service, _ = make_service(tmp_path, store, backup_cipher, secret_config)
        with pytest.raises(KeyCustodyError):
            service.create_backup("owner-1", now=NOW)

        for bad_entry in (
            AssetEntry("../escape", "image", "b" * 64, 1),
            AssetEntry(".env", "metadata", "b" * 64, 1),
            AssetEntry("id_rsa", "metadata", "b" * 64, 1),
            AssetEntry("server.key", "metadata", "b" * 64, 1),
            AssetEntry("asset-1", "private_key", "b" * 64, 1),
            AssetEntry("asset-2", "image", "not-a-sha", 1),
            AssetEntry("asset-3", "image", "b" * 64, -1),
        ):
            bad_assets = Providers(assets=FakeAssetManifest([bad_entry]))
            service, _ = make_service(tmp_path, store, backup_cipher, bad_assets)
            with pytest.raises(BackupIntegrityError):
                service.create_backup("owner-1", now=NOW)

        tiny_policy = BackupPolicy(max_artifact_bytes=10)
        service, _ = make_service(
            tmp_path,
            store,
            backup_cipher,
            Providers(),
            policy=tiny_policy,
        )
        with pytest.raises(BackupError):
            service.create_backup("owner-1", now=NOW)

        assert "live2d_model" in ALLOWED_ASSET_KINDS
        assert "private_key" not in ALLOWED_ASSET_KINDS
        assert ARTIFACT_CONFIG_EXPORT == "config_export.enc.json"
        assert ARTIFACT_TOMBSTONES == "tombstones.enc.json"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# Fail-closed restore: rollback and monotonic epoch/sequence
# ---------------------------------------------------------------------------


def test_blocked_restore_rolls_back_live_store_and_preserves_newer_data(
    tmp_path: Path,
) -> None:
    _, store, backup_cipher, providers, backup = create_backup(tmp_path)
    try:
        with store.write_transaction() as conn:
            conn.execute(
                "INSERT INTO snapshot_dirty(entity_type, entity_id, marked_at) "
                "VALUES ('memory', 'live-only', ?)",
                (to_iso(NOW),),
            )
        live_marker = store.update_meta(mode="blocked", last_snapshot_version=9)

        guard_verifier = make_verifier(
            tmp_path,
            store,
            backup_cipher,
            providers,
            auth_runner=FakeAuthRunner(guard_active=True),
        )
        guard_report = guard_verifier.verify_and_restore(
            backup.backup_id,
            owner_id="owner-1",
            trace_id="trace-1",
            now=NOW + timedelta(seconds=10),
        )
        assert guard_report.transition_ready is False
        assert guard_report.checks["auth"] == "failed"
        live_after_guard = store.read_meta()
        assert live_after_guard["mode"] == live_marker["mode"]
        assert live_after_guard["last_snapshot_version"] == 9
        with store.read_connection() as conn:
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM snapshot_dirty WHERE entity_id = 'live-only'"
                ).fetchone()[0]
                == 1
            )

        boundary_verifier = FakeBoundaryVerifier(result=False)
        boundary_report = make_verifier(
            tmp_path,
            store,
            backup_cipher,
            providers,
            boundary_verifier=boundary_verifier,
        ).verify_and_restore(
            backup.backup_id,
            owner_id="owner-1",
            trace_id="trace-2",
            now=NOW + timedelta(seconds=20),
        )
        assert boundary_report.transition_ready is False
        assert boundary_report.checks["boundary"] == "failed"
        live_after_boundary = store.read_meta()
        assert live_after_boundary["mode"] == live_marker["mode"]
        assert live_after_boundary["last_snapshot_version"] == 9
        with store.read_connection() as conn:
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM snapshot_dirty WHERE entity_id = 'live-only'"
                ).fetchone()[0]
                == 1
            )
        leftover = list(
            store.db_path.parent.glob(f".{store.db_path.name}.pre-restore-*.sqlite")
        )
        assert leftover == []
    finally:
        store.close()


def test_failed_rollback_preserves_pre_restore_copy_on_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, store, backup_cipher, providers, backup = create_backup(tmp_path)
    try:
        verifier = make_verifier(
            tmp_path,
            store,
            backup_cipher,
            providers,
            boundary_verifier=FakeBoundaryVerifier(result=False),
        )
        original_restore = store.restore_from
        calls = 0

        def failing_restore(path: Path) -> Any:
            nonlocal calls
            calls += 1
            if calls == 1:
                return original_restore(path)
            raise EmergencyError("restore failed")

        monkeypatch.setattr(store, "restore_from", failing_restore)
        with pytest.raises(BackupError, match="restore_rollback_failed"):
            verifier.verify_and_restore(
                backup.backup_id,
                owner_id="owner-1",
                trace_id="trace-1",
                now=NOW + timedelta(seconds=10),
            )
        assert calls >= 2
        preserved = list(
            store.db_path.parent.glob(f".{store.db_path.name}.pre-restore-*.sqlite")
        )
        assert len(preserved) == 1
        assert preserved[0].is_file()
        assert preserved[0].stat().st_size > 0
    finally:
        store.close()


def test_successful_restore_preserves_strict_epoch_and_sequence_monotonicity(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    try:
        backup_cipher = EmergencyCipher(
            tmp_path / "backup-keys.json", 1, create_if_missing=True
        )
        providers = Providers()
        service, active = make_service(tmp_path, store, backup_cipher, providers)
        backup = service.create_backup("owner-1", now=NOW)
        live = store.update_meta(owner_epoch=5, journal_sequence=10)
        assert live["owner_epoch"] == 5
        assert live["journal_sequence"] == 10

        verifier = make_verifier(tmp_path, store, backup_cipher, active)
        report = verifier.verify_and_restore(
            backup.backup_id,
            owner_id="owner-1",
            trace_id="trace-1",
            now=NOW + timedelta(seconds=10),
        )
        assert report.transition_ready is True
        assert report.restored_meta is not None
        assert report.restored_meta["owner_epoch"] == 6
        assert report.restored_meta["owner_epoch"] > 5
        assert report.restored_meta["journal_sequence"] == 10
        assert report.restored_meta["journal_sequence"] >= 10
        meta = store.read_meta()
        assert meta["owner_epoch"] == 6
        assert meta["journal_sequence"] == 10
        leftover = list(
            store.db_path.parent.glob(f".{store.db_path.name}.pre-restore-*.sqlite")
        )
        assert leftover == []
    finally:
        store.close()


def test_restore_verifier_cipher_provider_follows_rotated_key_ring(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    providers = Providers()
    try:
        backup_cipher = EmergencyCipher(
            tmp_path / "backup-keys.json", 1, create_if_missing=True
        )
        service, active = make_service(tmp_path, store, backup_cipher, providers)
        verifier = RestoreVerifier(
            store,
            backup_cipher,
            tmp_path / "backups",
            auth_restore_runner=active.auth_runner,
            tombstone_sink=active.tombstones,
            job_state=active.jobs,
            index_verifier=active.indexes,
            redis_rebuilder=active.redis,
            target=active.target,
            cipher_provider=lambda: service.backup_cipher,
        )
        first = service.create_backup("owner-1", now=NOW)
        service.rotate_key(2)
        second = service.create_backup("owner-1", now=NOW + timedelta(seconds=1))
        assert first.manifest.backup_key_version == 1
        assert second.manifest.backup_key_version == 2
        for created in (first, second):
            report = verifier.verify_and_restore(
                created.backup_id,
                owner_id="owner-1",
                trace_id="trace-1",
                now=NOW + timedelta(seconds=2),
            )
            assert report.transition_ready is True
            assert report.manifest is not None
            assert report.manifest.backup_key_version == (
                created.manifest.backup_key_version
            )
    finally:
        store.close()


def test_shared_operation_lock_serializes_create_backup_and_restore(
    tmp_path: Path,
) -> None:
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    try:
        backup_cipher = EmergencyCipher(
            tmp_path / "backup-keys.json", 1, create_if_missing=True
        )
        providers = Providers()
        operation_lock = threading.Lock()
        service, active = make_service(
            tmp_path,
            store,
            backup_cipher,
            providers,
            operation_lock=operation_lock,
        )
        verifier = make_verifier(
            tmp_path,
            store,
            backup_cipher,
            active,
            operation_lock=operation_lock,
        )
        first = service.create_backup("owner-1", now=NOW)
        barrier = threading.Barrier(2)
        created: list[Any] = []
        reports: list[Any] = []
        errors: list[BaseException] = []

        def run_backup() -> None:
            try:
                barrier.wait(timeout=5)
                created.append(
                    service.create_backup("owner-1", now=NOW + timedelta(seconds=1))
                )
            except BaseException as exc:  # noqa: BLE001 - asserted below
                errors.append(exc)

        def run_restore() -> None:
            try:
                barrier.wait(timeout=5)
                reports.append(
                    verifier.verify_and_restore(
                        first.backup_id,
                        owner_id="owner-1",
                        trace_id="trace-1",
                    )
                )
            except BaseException as exc:  # noqa: BLE001 - asserted below
                errors.append(exc)

        threads = [
            threading.Thread(target=run_backup, daemon=True),
            threading.Thread(target=run_restore, daemon=True),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30.0)
        assert not any(thread.is_alive() for thread in threads)
        assert errors == []
        assert len(created) == 1
        assert len(reports) == 1
        assert created[0].backup_id != first.backup_id
        report = reports[0]
        assert report.transition_ready is True
        assert report.checks["emergency_store"] == "ok"
        assert (
            service.backup_root / created[0].backup_id / ARTIFACT_MANIFEST
        ).is_file()
        assert (
            list(
                store.db_path.parent.glob(f".{store.db_path.name}.pre-restore-*.sqlite")
            )
            == []
        )
        assert store.read_meta()["mode"] == "normal"
    finally:
        store.close()


# ---------------------------------------------------------------------------
# PostgreSQL production adapters (PGlite integration)
# ---------------------------------------------------------------------------


async def _seed_pg_backup_tables(dsn: str) -> tuple[UUID, UUID]:
    assert await apply_migrations(dsn, Path("migrations")) != []
    owner_id = uuid4()
    persona_id = uuid4()
    conversation_id = uuid4()
    tombstone_id = uuid4()
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))
            await session.execute(
                insert(persona).values(
                    id=persona_id, owner_id=owner_id, name="Main", core_version=1
                )
            )
            await session.execute(
                insert(conversation).values(
                    id=conversation_id, owner_id=owner_id, persona_id=persona_id
                )
            )
            await session.execute(
                insert(job).values(
                    id=uuid4(),
                    owner_id=owner_id,
                    kind="backup-test",
                    priority_base=2,
                    priority_effective=2,
                    state="queued",
                    idempotency_key=f"key-{uuid4()}",
                    request_hash="hash",
                    max_attempts=3,
                    sequence=1,
                    payload={"kind": "test"},
                    created_at=NOW,
                    updated_at=NOW,
                )
            )
            await session.execute(
                insert(outbox).values(
                    event_id=uuid4(),
                    owner_id=owner_id,
                    topic="backup.test",
                    entity_type="memory",
                    entity_id=uuid4(),
                    payload={"logical": True},
                    schema_version=1,
                    created_at=NOW,
                    trace_id=uuid4(),
                )
            )
            await session.execute(
                insert(deletion_tombstone).values(
                    entity_type="memory",
                    entity_id=tombstone_id,
                    deleted_at=NOW,
                    scope_kind="owner_shared",
                    version=1,
                    propagation_state="propagated",
                )
            )
    finally:
        await engine.dispose()
    return tombstone_id, owner_id


async def _delete_pg_tombstone(dsn: str, entity_id: UUID) -> None:
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    try:
        async with sessions() as session, session.begin():
            await session.execute(
                delete(deletion_tombstone).where(
                    deletion_tombstone.c.entity_type == "memory",
                    deletion_tombstone.c.entity_id == entity_id,
                )
            )
    finally:
        await engine.dispose()


def test_pg_backup_adapters_round_trip_on_pglite(
    tmp_path: Path, postgres_dsn: str
) -> None:
    tombstone_id, owner_id = asyncio.run(_seed_pg_backup_tables(postgres_dsn))
    cipher = make_cipher(tmp_path)
    store = make_store(tmp_path, cipher)
    try:
        backup_cipher = EmergencyCipher(
            tmp_path / "backup-keys.json", 1, create_if_missing=True
        )
        service = BackupService(
            store,
            backup_cipher,
            tmp_path / "backups",
            chat_keys_ref=tmp_path / "chat-keys.json",
            emergency_keys_ref=store.cipher.key_path,
            postgres_export=SqlAlchemyPostgresExporter(postgres_dsn),
            config_export=DictConfigExportProvider(
                {"secret_generation": 3, "server": {"timezone": "UTC"}}
            ),
            asset_manifest=StaticAssetManifestProvider(
                [
                    AssetEntry(
                        asset_id="live2d-main",
                        kind="live2d_model",
                        sha256="a" * 64,
                        size_bytes=1234,
                    )
                ]
            ),
            auth_manifest=FakeAuthManifest(),
            job_state=SqlAlchemyJobStateProvider(postgres_dsn),
            tombstone_sink=SqlAlchemyTombstoneSink(postgres_dsn),
        )
        backup = service.create_backup("owner-1", now=NOW)
        assert backup.manifest.job_counts == {
            "job_queued": 1,
            "outbox_pending": 1,
        }
        assert backup.manifest.tombstone_count == 1

        exported_payload = json.loads(
            SqlAlchemyPostgresExporter(postgres_dsn).export_logical()
        )
        assert exported_payload["tables"]["owner"][0]["id"] == str(owner_id)
        assert exported_payload["tables"]["conversation"][0]["owner_id"] == str(
            owner_id
        )
        assert exported_payload["tables"]["deletion_tombstone"][0]["entity_id"] == (
            str(tombstone_id)
        )
        assert isinstance(exported_payload["tables"]["owner"][0]["created_at"], str)

        asyncio.run(_delete_pg_tombstone(postgres_dsn, tombstone_id))

        verifier = RestoreVerifier(
            store,
            backup_cipher,
            tmp_path / "backups",
            auth_restore_runner=FakeAuthRunner(),
            tombstone_sink=SqlAlchemyTombstoneSink(postgres_dsn),
            job_state=SqlAlchemyJobStateProvider(postgres_dsn),
            index_verifier=SqlAlchemyIndexVerifier(postgres_dsn),
            redis_rebuilder=CallableRedisRebuilder(lambda: True),
            target=FakeReceiptTarget(),
        )
        report = verifier.verify_and_restore(
            backup.backup_id,
            owner_id="owner-1",
            trace_id="trace-1",
            now=NOW + timedelta(seconds=10),
        )
        assert report.transition_ready is True
        assert report.checks["indexes"] == "ok"
        assert report.checks["jobs"] == "ok"
        assert report.checks["tombstones"] == "ok"
        assert report.tombstone_report.applied == 1
    finally:
        store.close()
