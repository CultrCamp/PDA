"""Encrypted regular backups, restore verification and tombstone re-application.

Implements the Issue #40 backup/restore layer on top of the emergency SQLite
store, the emergency cipher, and the normalized auth backup manifest. No raw
SQL is built in this module: persistent operations go through the emergency
store and journal APIs, while PostgreSQL/Redis/asset/index work is injected via
small protocols so production wiring and unit tests share the same contract.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import UUID

from pda_persistence.auth_restore import AuthBackupManifest
from pda_persistence.emergency.crypto import EmergencyCipher
from pda_persistence.emergency.journal import EmergencyJournal, JournalEntry
from pda_persistence.emergency.mode import parse_iso, to_iso
from pda_persistence.emergency.replay import ReceiptState, UnknownEffect
from pda_persistence.emergency.schema import (
    EMERGENCY_SCHEMA_VERSION,
    CorruptionDetected,
    EmergencyError,
    EmergencyMeta,
    PermissionDeniedError,
    SchemaMismatchError,
)
from pda_persistence.emergency.snapshot import (
    FORBIDDEN_PAYLOAD_KEYS,
    SnapshotProjector,
)
from pda_persistence.emergency.store import EmergencyStore, validate_local_filesystem

BACKUP_ID_PATTERN = re.compile(r"^[a-z0-9-]{8,64}$")
_SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
_ARTIFACT_NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.-]*$")
_SAFE_REASON_PATTERN = re.compile(r"^[a-z0-9_]{1,64}$")

BACKUP_KIND_REGULAR = "regular"
AUTH_BACKUP_SCHEMA_VERSION = 1

ARTIFACT_EMERGENCY_SQLITE = "emergency.sqlite"
ARTIFACT_POSTGRES_EXPORT = "pg_export.enc.json"
ARTIFACT_CONFIG_EXPORT = "config_export.enc.json"
ARTIFACT_ASSETS = "assets.json"
ARTIFACT_TOMBSTONES = "tombstones.enc.json"
ARTIFACT_MANIFEST = "manifest.enc.json"
BACKUP_ARTIFACT_NAMES: tuple[str, ...] = (
    ARTIFACT_EMERGENCY_SQLITE,
    ARTIFACT_POSTGRES_EXPORT,
    ARTIFACT_CONFIG_EXPORT,
    ARTIFACT_ASSETS,
    ARTIFACT_TOMBSTONES,
)

SNAPSHOT_SCOPE: tuple[str, ...] = ("emergency_snapshot", "minimal_operating_set")
REGULAR_BACKUP_SCOPE: tuple[str, ...] = (
    "postgres_logical",
    "emergency_sqlite_consistent",
    "config_encrypted",
    "asset_manifest",
    "checksums",
)

ALLOWED_ASSET_KINDS: frozenset[str] = frozenset(
    {
        "asset",
        "asset_manifest",
        "audio",
        "avatar",
        "background",
        "character",
        "character_asset",
        "document",
        "expression",
        "font",
        "icon",
        "image",
        "license",
        "live2d",
        "live2d_expression",
        "live2d_model",
        "live2d_motion",
        "live2d_physics",
        "live2d_pose",
        "live2d_texture",
        "manifest",
        "metadata",
        "model",
        "model_asset",
        "motion",
        "music",
        "physics",
        "pose",
        "reference_audio",
        "sound",
        "sprite",
        "texture",
        "thumbnail",
        "video",
        "voice",
        "voice_model",
    }
)
_SECRET_ASSET_MARKERS: tuple[str, ...] = (
    ".env",
    "credential",
    "id_ed25519",
    "id_rsa",
    "password",
    "private_key",
    "secret",
)
_SECRET_ASSET_SUFFIXES: tuple[str, ...] = (
    ".jks",
    ".kdbx",
    ".key",
    ".keystore",
    ".p12",
    ".pem",
    ".pfx",
)
_REQUIRED_RESTORE_CHECKS: tuple[str, ...] = (
    "manifest",
    "artifacts",
    "schema",
    "emergency_store",
    "auth",
    "config",
    "indexes",
    "jobs",
    "tombstones",
    "effects",
    "redis",
)
_MAX_STATE_RECORDS = 10


class BackupError(EmergencyError):
    """Base error for encrypted backup and restore operations."""


class BackupIntegrityError(BackupError):
    """A backup artifact, manifest or checksum failed verification."""


class KeyCustodyError(BackupError):
    """Backup key custody or secret-export rules were violated."""


class BackupConflictError(BackupError):
    """A backup key version or backup identifier conflicts with existing state."""


type TombstoneApplyResult = Literal[
    "applied", "present", "conflict", "skipped_unsupported"
]
type OffsiteStatus = Literal["disabled", "uploaded", "failed"]


class _MappingAccess:
    """Small helper allowing attribute and item access on frozen views."""

    def __getitem__(self, key: str) -> object:
        if not isinstance(key, str) or not hasattr(self, key):
            raise KeyError(key)
        return getattr(self, key)

    def keys(self) -> tuple[str, ...]:
        names = getattr(self, "__dataclass_fields__", None)
        if isinstance(names, Mapping):
            return tuple(str(name) for name in names)
        return ()


@dataclass(frozen=True, slots=True)
class RestoreLimits(_MappingAccess):
    max_artifact_bytes: int
    owner_authenticated: bool = True
    restore_guard_fail_closed: bool = True


@dataclass(frozen=True, slots=True)
class PostRetentionPolicy(_MappingAccess):
    tombstone_reapply: bool = True
    backup_retention_days: int = 30
    backup_retention_count: int = 7
    offsite_enabled: bool = False
    external_provider_copies_removed: bool = False


@dataclass(frozen=True, slots=True)
class BackupPolicy:
    retention_count: int = 7
    retention_days: int = 30
    rpo_target_seconds: int = 86400
    rto_target_seconds: int = 3600
    max_artifact_bytes: int = 512 * 1024 * 1024
    offsite_enabled: bool = False
    offsite_ref: str | None = None

    def __post_init__(self) -> None:
        _require_nonneg_int(self.retention_count, "retention_count")
        _require_nonneg_int(self.retention_days, "retention_days")
        _require_positive_int(self.rpo_target_seconds, "rpo_target_seconds")
        _require_positive_int(self.rto_target_seconds, "rto_target_seconds")
        _require_positive_int(self.max_artifact_bytes, "max_artifact_bytes")
        if not isinstance(self.offsite_enabled, bool):
            raise TypeError("offsite_enabled must be a boolean")
        if self.offsite_ref is not None and (
            not isinstance(self.offsite_ref, str) or not self.offsite_ref
        ):
            raise ValueError("offsite_ref must be a non-empty string or None")

    def to_view(self) -> BackupPolicyView:
        return BackupPolicyView(
            snapshot_scope=SNAPSHOT_SCOPE,
            regular_backup_scope=REGULAR_BACKUP_SCOPE,
            redis_backed_up=False,
            rpo_target_seconds=self.rpo_target_seconds,
            rto_target_seconds=self.rto_target_seconds,
            restore_limits=RestoreLimits(max_artifact_bytes=self.max_artifact_bytes),
            post_retention_policy=PostRetentionPolicy(
                tombstone_reapply=True,
                backup_retention_days=self.retention_days,
                backup_retention_count=self.retention_count,
                offsite_enabled=self.offsite_enabled,
                external_provider_copies_removed=False,
            ),
        )


@dataclass(frozen=True, slots=True)
class BackupPolicyView:
    snapshot_scope: tuple[str, ...]
    regular_backup_scope: tuple[str, ...]
    redis_backed_up: bool
    rpo_target_seconds: int
    rto_target_seconds: int
    restore_limits: RestoreLimits
    post_retention_policy: PostRetentionPolicy


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    sha256: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class AssetEntry:
    asset_id: str
    kind: str
    sha256: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class TombstoneRecord:
    entity_type: str
    entity_id: str
    version: int
    deleted_at: str


@dataclass(frozen=True, slots=True)
class BackupManifest:
    backup_id: str
    kind: str = BACKUP_KIND_REGULAR
    created_at: str = ""
    emergency_schema_version: int = EMERGENCY_SCHEMA_VERSION
    emergency_key_id: str = ""
    backup_key_id: str = ""
    backup_key_version: int = 1
    artifacts: dict[str, ArtifactRef] = field(default_factory=dict)
    auth: dict[str, Any] = field(default_factory=dict)
    snapshot_version: int = 0
    snapshot_at: str | None = None
    journal_sequence: int = 0
    owner_epoch: int = 0
    tombstone_count: int = 0
    tombstone_digest: str = ""
    job_counts: dict[str, int] = field(default_factory=dict)
    secret_generation: int = 0
    asset_count: int = 0
    asset_manifest_sha256: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.backup_id, str) or not BACKUP_ID_PATTERN.fullmatch(
            self.backup_id
        ):
            raise ValueError("backup_id is invalid")

    def to_dict(self) -> dict[str, Any]:
        return {
            "backup_id": self.backup_id,
            "kind": self.kind,
            "created_at": self.created_at,
            "emergency_schema_version": self.emergency_schema_version,
            "emergency_key_id": self.emergency_key_id,
            "backup_key_id": self.backup_key_id,
            "backup_key_version": self.backup_key_version,
            "artifacts": {
                name: {"sha256": ref.sha256, "size_bytes": ref.size_bytes}
                for name, ref in sorted(self.artifacts.items())
            },
            "auth": _jsonify(self.auth),
            "snapshot_version": self.snapshot_version,
            "snapshot_at": self.snapshot_at,
            "journal_sequence": self.journal_sequence,
            "owner_epoch": self.owner_epoch,
            "tombstone_count": self.tombstone_count,
            "tombstone_digest": self.tombstone_digest,
            "job_counts": dict(sorted(self.job_counts.items())),
            "secret_generation": self.secret_generation,
            "asset_count": self.asset_count,
            "asset_manifest_sha256": self.asset_manifest_sha256,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BackupManifest:
        if not isinstance(data, Mapping):
            raise BackupIntegrityError("manifest_invalid")
        try:
            backup_id = _expect_str(data.get("backup_id"), "backup_id")
            kind = _expect_str(data.get("kind"), "kind")
            created_at = _expect_str(data.get("created_at"), "created_at")
            emergency_schema_version = _expect_int(
                data.get("emergency_schema_version"), "emergency_schema_version"
            )
            emergency_key_id = _expect_str(
                data.get("emergency_key_id"), "emergency_key_id"
            )
            backup_key_id = _expect_str(data.get("backup_key_id"), "backup_key_id")
            backup_key_version = _expect_int(
                data.get("backup_key_version"), "backup_key_version"
            )
            if backup_key_version <= 0:
                raise ValueError("backup_key_version must be positive")
            artifacts_raw = data.get("artifacts")
            if not isinstance(artifacts_raw, Mapping):
                raise TypeError("artifacts must be a mapping")
            artifacts: dict[str, ArtifactRef] = {}
            for name, raw_ref in artifacts_raw.items():
                if not isinstance(name, str) or not _ARTIFACT_NAME_PATTERN.fullmatch(
                    name
                ):
                    raise ValueError("artifact name is invalid")
                if not isinstance(raw_ref, Mapping):
                    raise TypeError("artifact reference is invalid")
                ref = ArtifactRef(
                    sha256=_expect_sha256(raw_ref.get("sha256")),
                    size_bytes=_expect_nonneg_int(
                        raw_ref.get("size_bytes"), "size_bytes"
                    ),
                )
                artifacts[name] = ref
            auth_raw = data.get("auth")
            if not isinstance(auth_raw, Mapping):
                raise TypeError("auth manifest must be a mapping")
            snapshot_at_raw = data.get("snapshot_at")
            if snapshot_at_raw is not None and not isinstance(snapshot_at_raw, str):
                raise ValueError("snapshot_at must be a string or null")
            job_counts_raw = data.get("job_counts")
            if not isinstance(job_counts_raw, Mapping):
                raise TypeError("job_counts must be a mapping")
            job_counts = {
                _expect_str(key, "job_counts key"): _expect_nonneg_int(
                    value, "job_counts value"
                )
                for key, value in job_counts_raw.items()
            }
            tombstone_digest_value = _expect_str(
                data.get("tombstone_digest"), "tombstone_digest"
            )
            if tombstone_digest_value and not _SHA256_PATTERN.fullmatch(
                tombstone_digest_value
            ):
                raise ValueError("tombstone_digest is invalid")
            asset_manifest_sha256 = _expect_str(
                data.get("asset_manifest_sha256"), "asset_manifest_sha256"
            )
            if asset_manifest_sha256 and not _SHA256_PATTERN.fullmatch(
                asset_manifest_sha256
            ):
                raise ValueError("asset_manifest_sha256 is invalid")
            return cls(
                backup_id=backup_id,
                kind=kind,
                created_at=created_at,
                emergency_schema_version=emergency_schema_version,
                emergency_key_id=emergency_key_id,
                backup_key_id=backup_key_id,
                backup_key_version=backup_key_version,
                artifacts=artifacts,
                auth=dict(auth_raw),
                snapshot_version=_expect_nonneg_int(
                    data.get("snapshot_version"), "snapshot_version"
                ),
                snapshot_at=snapshot_at_raw,
                journal_sequence=_expect_nonneg_int(
                    data.get("journal_sequence"), "journal_sequence"
                ),
                owner_epoch=_expect_nonneg_int(data.get("owner_epoch"), "owner_epoch"),
                tombstone_count=_expect_nonneg_int(
                    data.get("tombstone_count"), "tombstone_count"
                ),
                tombstone_digest=tombstone_digest_value,
                job_counts=job_counts,
                secret_generation=_expect_nonneg_int(
                    data.get("secret_generation"), "secret_generation"
                ),
                asset_count=_expect_nonneg_int(data.get("asset_count"), "asset_count"),
                asset_manifest_sha256=asset_manifest_sha256,
            )
        except BackupIntegrityError:
            raise
        except (TypeError, ValueError) as exc:
            raise BackupIntegrityError("manifest_invalid") from exc


class PostgresExportProvider(Protocol):
    def export_logical(self) -> bytes: ...


class ConfigExportProvider(Protocol):
    def export_config(self) -> Mapping[str, Any]: ...


class AssetManifestProvider(Protocol):
    def list_assets(self) -> Sequence[AssetEntry]: ...


class AuthManifestProvider(Protocol):
    def capture(self) -> AuthBackupManifest: ...


class TombstoneSink(Protocol):
    def existing_tombstones(self) -> frozenset[tuple[str, str]]: ...

    def apply_tombstone(self, record: TombstoneRecord) -> TombstoneApplyResult: ...

    def entity_present(self, entity_type: str, entity_id: str) -> bool: ...


class JobStateProvider(Protocol):
    def summarize(self) -> Mapping[str, int]: ...

    def block_completed(self) -> int: ...


class IndexVerifier(Protocol):
    def verify(self) -> bool: ...


class RedisRebuilder(Protocol):
    def rebuild(self) -> bool: ...


class OffsiteSink(Protocol):
    def upload(self, backup_id: str, backup_dir: Path) -> bool: ...


class BoundaryVerifier(Protocol):
    def verify(
        self, manifest: BackupManifest, restored_meta: EmergencyMeta
    ) -> bool: ...


class ReceiptStateProvider(Protocol):
    def receipt_state(self, entry: JournalEntry) -> ReceiptState: ...


class AuthRestoreRunner(Protocol):
    def __call__(self, auth_manifest: dict[str, Any]) -> object: ...


@dataclass(frozen=True, slots=True)
class TombstoneReport:
    applied: int = 0
    present: int = 0
    conflict: int = 0
    resurrection_blocked: int = 0
    skipped_unsupported: int = 0


@dataclass(frozen=True, slots=True)
class RestoreConflict:
    entity_type: str
    entity_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class BackupFailureRecord:
    operation: str
    reason: str
    at: str | None = None


@dataclass(frozen=True, slots=True)
class BackupConflictRecord:
    operation: str
    reason: str
    at: str | None = None
    count: int = 1


@dataclass(frozen=True, slots=True)
class BackupResult:
    backup_id: str
    created_at: str
    backup_dir: Path
    manifest: BackupManifest
    offsite_status: OffsiteStatus
    pruned_backup_ids: tuple[str, ...] = ()

    @property
    def artifact_count(self) -> int:
        return len(self.manifest.artifacts)


@dataclass(frozen=True, slots=True)
class BackupStatus:
    policy: BackupPolicyView
    last_backup_id: str | None = None
    last_backup_at: str | None = None
    last_backup_kind: str | None = None
    last_backup_offsite_status: str | None = None
    last_backup_artifact_count: int = 0
    last_backup_tombstone_count: int = 0
    last_restore_backup_id: str | None = None
    last_restore_at: str | None = None
    last_restore_transition_ready: bool | None = None
    last_restore_measured_rpo_seconds: float | None = None
    last_restore_measured_rto_seconds: float | None = None
    last_restore_loss_window_seconds: float | None = None
    last_restore_snapshot_recovery_point_at: str | None = None
    last_restore_regular_backup_recovery_point_at: str | None = None
    last_restore_failure_reason: str | None = None
    failures: tuple[BackupFailureRecord, ...] = ()
    conflicts: tuple[BackupConflictRecord, ...] = ()

    @property
    def policy_view(self) -> BackupPolicyView:
        return self.policy

    @property
    def last_backup(self) -> dict[str, object]:
        return {
            "backup_id": self.last_backup_id,
            "at": self.last_backup_at,
            "kind": self.last_backup_kind,
            "offsite_status": self.last_backup_offsite_status,
            "artifact_count": self.last_backup_artifact_count,
            "tombstone_count": self.last_backup_tombstone_count,
        }

    @property
    def last_restore(self) -> dict[str, object]:
        return {
            "backup_id": self.last_restore_backup_id,
            "at": self.last_restore_at,
            "transition_ready": self.last_restore_transition_ready,
            "measured_rpo_seconds": self.last_restore_measured_rpo_seconds,
            "measured_rto_seconds": self.last_restore_measured_rto_seconds,
            "loss_window_seconds": self.last_restore_loss_window_seconds,
            "snapshot_recovery_point_at": (
                self.last_restore_snapshot_recovery_point_at
            ),
            "regular_backup_recovery_point_at": (
                self.last_restore_regular_backup_recovery_point_at
            ),
            "failure_reason": self.last_restore_failure_reason,
        }


@dataclass(frozen=True, slots=True)
class RestoreReport:
    backup_id: str
    status: str
    transition_ready: bool
    checks: dict[str, str]
    failure_reason: str | None
    failure_reasons: tuple[str, ...]
    manifest: BackupManifest | None
    restored_meta: EmergencyMeta | None
    auth_restore_guard_active: bool
    tombstone_report: TombstoneReport
    conflicts: tuple[RestoreConflict, ...]
    unknown_effects: tuple[UnknownEffect, ...]
    blocked_completed_effects: int
    snapshot_recovery_point_at: str | None
    regular_backup_recovery_point_at: str | None
    measured_rpo_seconds: float
    measured_rto_seconds: float
    loss_window_seconds: float
    started_at: datetime | None = None
    completed_at: datetime | None = None

    @property
    def conflict_count(self) -> int:
        return len(self.conflicts)

    @property
    def unknown_effect_count(self) -> int:
        return len(self.unknown_effects)


class TombstoneReapplier:
    """Re-apply tombstones without overwriting conflicts or resurrecting data."""

    def __init__(self, sink: TombstoneSink) -> None:
        self._sink = sink

    def reapply(self, tombstones: Iterable[TombstoneRecord]) -> TombstoneReport:
        records = list(tombstones)
        raw_existing = self._sink.existing_tombstones()
        existing: set[tuple[str, str]] = set()
        for item in raw_existing:
            if (
                not isinstance(item, tuple)
                or len(item) != 2
                or not isinstance(item[0], str)
                or not isinstance(item[1], str)
            ):
                raise BackupError("invalid_tombstone_set")
            existing.add((item[0], item[1]))
        applied = 0
        present = 0
        conflict = 0
        resurrection_blocked = 0
        skipped_unsupported = 0
        for record in records:
            key = (record.entity_type, record.entity_id)
            if key in existing:
                present += 1
                continue
            was_present = bool(
                self._sink.entity_present(record.entity_type, record.entity_id)
            )
            result = self._sink.apply_tombstone(record)
            if result == "applied":
                applied += 1
                if was_present:
                    resurrection_blocked += 1
            elif result == "present":
                present += 1
            elif result == "conflict":
                conflict += 1
            elif result == "skipped_unsupported":
                skipped_unsupported += 1
            else:
                raise BackupError("invalid_tombstone_result")
        return TombstoneReport(
            applied=applied,
            present=present,
            conflict=conflict,
            resurrection_blocked=resurrection_blocked,
            skipped_unsupported=skipped_unsupported,
        )


def backup_artifact_aad(backup_id: str, artifact_name: str) -> str:
    return f"backup:{backup_id}:{artifact_name}"


def tombstone_digest(records: Iterable[TombstoneRecord]) -> str:
    ordered = sorted(
        records,
        key=lambda record: (
            record.entity_type,
            record.entity_id,
            record.version,
            record.deleted_at,
        ),
    )
    hasher = hashlib.sha256()
    for record in ordered:
        line = json.dumps(
            [
                record.entity_type,
                record.entity_id,
                record.version,
                record.deleted_at,
            ],
            ensure_ascii=True,
            separators=(",", ":"),
        )
        hasher.update(line.encode("utf-8"))
        hasher.update(b"\n")
    return hasher.hexdigest()


class BackupService:
    """Create encrypted regular backups with retention and offsite handling."""

    def __init__(
        self,
        store: EmergencyStore,
        backup_cipher: EmergencyCipher,
        backup_root: Path | str,
        *,
        chat_keys_ref: Path | str,
        emergency_keys_ref: Path | str,
        postgres_export: PostgresExportProvider,
        config_export: ConfigExportProvider,
        asset_manifest: AssetManifestProvider,
        auth_manifest: AuthManifestProvider,
        job_state: JobStateProvider,
        policy: BackupPolicy | None = None,
        offsite_sink: OffsiteSink | None = None,
        tombstone_sink: TombstoneSink | None = None,
        clock: Callable[[], datetime] | None = None,
        operation_lock: threading.Lock | None = None,
    ) -> None:
        self._store = store
        self._backup_cipher = backup_cipher
        self._backup_root = Path(backup_root)
        self._postgres_export = postgres_export
        self._config_export = config_export
        self._asset_manifest = asset_manifest
        self._auth_manifest = auth_manifest
        self._job_state = job_state
        self._policy = policy or BackupPolicy()
        self._offsite_sink = offsite_sink
        self._tombstone_sink = tombstone_sink
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = operation_lock if operation_lock is not None else threading.Lock()
        self._validate_root()
        _validate_key_custody(
            backup_cipher,
            self._backup_root,
            chat_keys_ref=chat_keys_ref,
            emergency_keys_ref=emergency_keys_ref,
        )

    @property
    def backup_cipher(self) -> EmergencyCipher:
        return self._backup_cipher

    @property
    def policy(self) -> BackupPolicy:
        return self._policy

    @property
    def backup_root(self) -> Path:
        return self._backup_root

    def _validate_root(self) -> None:
        validate_local_filesystem(self._backup_root)
        if self._backup_root.is_symlink():
            raise PermissionDeniedError("backup root must not be a symlink")

    def create_backup(
        self, owner_id: str | UUID, *, now: datetime | None = None
    ) -> BackupResult:
        if isinstance(owner_id, UUID):
            owner_id = str(owner_id)
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("owner_id must not be empty")
        created = _as_utc(now if now is not None else self._clock())
        created_iso = to_iso(created)
        backup_id = _new_backup_id(created)
        with self._lock:
            try:
                return self._create_locked(backup_id, created, created_iso)
            except EmergencyError as exc:
                self._record_failure("backup_create", _safe_reason(exc), created_iso)
                raise

    def _create_locked(
        self, backup_id: str, created: datetime, created_iso: str
    ) -> BackupResult:
        self._validate_root()
        _ensure_directory(self._backup_root)
        final_dir = self._backup_root / backup_id
        if final_dir.exists() or final_dir.is_symlink():
            raise BackupConflictError("backup_id_collision")
        staging_dir: Path | None = self._backup_root / (
            f".staging-{backup_id}-{secrets.token_hex(4)}"
        )
        try:
            _create_private_directory(staging_dir)
            db_path = staging_dir / ARTIFACT_EMERGENCY_SQLITE
            self._store.backup_to(db_path)
            self._check_artifact_size(db_path)
            artifacts: dict[str, ArtifactRef] = {}
            artifacts[ARTIFACT_EMERGENCY_SQLITE] = _artifact_ref(db_path)

            try:
                raw_pg = self._postgres_export.export_logical()
            except Exception as exc:
                raise BackupError("postgres_export_failed") from exc
            if not isinstance(raw_pg, (bytes, bytearray, memoryview)):
                raise BackupError("postgres_export_invalid")
            pg_bytes = bytes(raw_pg)
            if len(pg_bytes) > self._policy.max_artifact_bytes:
                raise BackupError("artifact_too_large")
            pg_payload = {
                "artifact": "pg_export",
                "encoding": "base64",
                "data": base64.b64encode(pg_bytes).decode("ascii"),
                "raw_sha256": _sha256_hex(pg_bytes),
            }
            pg_path = staging_dir / ARTIFACT_POSTGRES_EXPORT
            _write_private_file(
                pg_path,
                _encrypt_artifact(
                    self._backup_cipher,
                    backup_id,
                    ARTIFACT_POSTGRES_EXPORT,
                    pg_payload,
                ),
            )
            self._check_artifact_size(pg_path)
            artifacts[ARTIFACT_POSTGRES_EXPORT] = _artifact_ref(pg_path)

            try:
                raw_config = self._config_export.export_config()
            except Exception as exc:
                raise BackupError("config_export_failed") from exc
            if not isinstance(raw_config, Mapping):
                raise BackupError("config_export_invalid")
            config_payload = _normalize_json_mapping(raw_config)
            _check_forbidden_config_keys(config_payload)
            try:
                secret_generation = _extract_secret_generation(config_payload)
            except ValueError as exc:
                raise BackupError("secret_generation_invalid") from exc
            config_path = staging_dir / ARTIFACT_CONFIG_EXPORT
            _write_private_file(
                config_path,
                _encrypt_artifact(
                    self._backup_cipher,
                    backup_id,
                    ARTIFACT_CONFIG_EXPORT,
                    config_payload,
                ),
            )
            self._check_artifact_size(config_path)
            artifacts[ARTIFACT_CONFIG_EXPORT] = _artifact_ref(config_path)

            try:
                raw_assets = self._asset_manifest.list_assets()
            except Exception as exc:
                raise BackupError("asset_manifest_failed") from exc
            asset_entries = _validate_asset_entries(raw_assets)
            assets_bytes = _json_bytes(
                [
                    {
                        "asset_id": entry.asset_id,
                        "kind": entry.kind,
                        "sha256": entry.sha256,
                        "size_bytes": entry.size_bytes,
                    }
                    for entry in asset_entries
                ]
            )
            assets_path = staging_dir / ARTIFACT_ASSETS
            _write_private_file(assets_path, assets_bytes)
            self._check_artifact_size(assets_path)
            artifacts[ARTIFACT_ASSETS] = _artifact_ref(assets_path)
            asset_manifest_sha256 = _sha256_hex(assets_bytes)
            asset_count = len(asset_entries)

            tombstones = self._collect_tombstones(created_iso)
            tombstone_payload = {
                "tombstones": [
                    {
                        "entity_type": record.entity_type,
                        "entity_id": record.entity_id,
                        "version": record.version,
                        "deleted_at": record.deleted_at,
                    }
                    for record in tombstones
                ]
            }
            tombstones_path = staging_dir / ARTIFACT_TOMBSTONES
            _write_private_file(
                tombstones_path,
                _encrypt_artifact(
                    self._backup_cipher,
                    backup_id,
                    ARTIFACT_TOMBSTONES,
                    tombstone_payload,
                ),
            )
            self._check_artifact_size(tombstones_path)
            artifacts[ARTIFACT_TOMBSTONES] = _artifact_ref(tombstones_path)
            tombstone_digest_value = tombstone_digest(tombstones)

            meta = self._store.read_meta()
            snapshot_version = _meta_nonneg_int(meta, "last_snapshot_version", 0)
            snapshot_at = _meta_optional_str(meta, "last_snapshot_at")
            journal_sequence = _meta_nonneg_int(meta, "journal_sequence", 0)
            owner_epoch = _meta_nonneg_int(meta, "owner_epoch", 0)
            emergency_key_id = _meta_str(meta, "key_id", self._store.key_id)
            emergency_schema_version = _meta_nonneg_int(
                meta, "schema_version", EMERGENCY_SCHEMA_VERSION
            )

            try:
                raw_job_counts = self._job_state.summarize()
            except Exception as exc:
                raise BackupError("job_state_unavailable") from exc
            job_counts = _normalize_job_counts(raw_job_counts)

            try:
                auth_manifest = self._auth_manifest.capture()
            except Exception as exc:
                raise BackupError("auth_manifest_failed") from exc
            auth_payload = _auth_manifest_to_dict(auth_manifest)
            _validate_auth_manifest(auth_payload)

            manifest = BackupManifest(
                backup_id=backup_id,
                kind=BACKUP_KIND_REGULAR,
                created_at=created_iso,
                emergency_schema_version=emergency_schema_version,
                emergency_key_id=emergency_key_id,
                backup_key_id=self._backup_cipher.key_id,
                backup_key_version=self._backup_cipher.key_version,
                artifacts=artifacts,
                auth=auth_payload,
                snapshot_version=snapshot_version,
                snapshot_at=snapshot_at,
                journal_sequence=journal_sequence,
                owner_epoch=owner_epoch,
                tombstone_count=len(tombstones),
                tombstone_digest=tombstone_digest_value,
                job_counts=job_counts,
                secret_generation=secret_generation,
                asset_count=asset_count,
                asset_manifest_sha256=asset_manifest_sha256,
            )
            manifest_path = staging_dir / ARTIFACT_MANIFEST
            _write_private_file(
                manifest_path,
                _encrypt_artifact(
                    self._backup_cipher,
                    backup_id,
                    ARTIFACT_MANIFEST,
                    manifest.to_dict(),
                ),
            )
            self._check_artifact_size(manifest_path)
            _fsync_directory(staging_dir)
            if final_dir.exists() or final_dir.is_symlink():
                raise BackupConflictError("backup_id_collision")
            os.replace(staging_dir, final_dir)
            staging_dir = None
            _fsync_directory(self._backup_root)
            if os.name != "nt":
                with suppress(OSError):
                    os.chmod(final_dir, 0o700)

            pruned = self._prune_backups(now=created, keep_id=backup_id)
            offsite_status = self._upload_offsite(backup_id, final_dir, created_iso)
            self._record_backup_success(manifest, offsite_status, created_iso)
            return BackupResult(
                backup_id=backup_id,
                created_at=created_iso,
                backup_dir=final_dir,
                manifest=manifest,
                offsite_status=offsite_status,
                pruned_backup_ids=pruned,
            )
        except EmergencyError:
            raise
        except OSError as exc:
            raise BackupError("backup_create_failed") from exc
        except Exception as exc:
            raise BackupError("backup_create_failed") from exc
        finally:
            if staging_dir is not None and staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)

    def rotate_key(self, new_version: int) -> EmergencyCipher:
        if (
            isinstance(new_version, bool)
            or not isinstance(new_version, int)
            or new_version <= 0
        ):
            raise ValueError("new_version must be a positive integer")
        with self._lock:
            key_path = self._backup_cipher.key_path
            ring = _read_backup_key_ring(key_path)
            versions = {int(version) for version in ring}
            if new_version in versions:
                raise BackupConflictError("key_version_exists")
            if new_version <= max(versions, default=0):
                raise BackupConflictError("key_version_not_newer")
            ring[str(new_version)] = base64.b64encode(secrets.token_bytes(32)).decode(
                "ascii"
            )
            _atomic_write_private(key_path, _json_bytes(ring))
            try:
                cipher = EmergencyCipher(key_path, new_version)
            except EmergencyError as exc:
                raise KeyCustodyError("backup_key_ring_invalid") from exc
            self._backup_cipher = cipher
            return cipher

    def status(self) -> BackupStatus:
        state = _load_last_state(self._backup_root)
        return BackupStatus(
            policy=self._policy.to_view(),
            last_backup_id=_state_str(state, "last_backup_id"),
            last_backup_at=_state_str(state, "last_backup_at"),
            last_backup_kind=_state_str(state, "last_backup_kind"),
            last_backup_offsite_status=_state_str(state, "last_backup_offsite_status"),
            last_backup_artifact_count=_state_int(
                state, "last_backup_artifact_count", 0
            ),
            last_backup_tombstone_count=_state_int(
                state, "last_backup_tombstone_count", 0
            ),
            last_restore_backup_id=_state_str(state, "last_restore_backup_id"),
            last_restore_at=_state_str(state, "last_restore_at"),
            last_restore_transition_ready=_state_bool(
                state, "last_restore_transition_ready"
            ),
            last_restore_measured_rpo_seconds=_state_float(
                state, "last_restore_measured_rpo_seconds"
            ),
            last_restore_measured_rto_seconds=_state_float(
                state, "last_restore_measured_rto_seconds"
            ),
            last_restore_loss_window_seconds=_state_float(
                state, "last_restore_loss_window_seconds"
            ),
            last_restore_snapshot_recovery_point_at=_state_str(
                state, "last_restore_snapshot_recovery_point_at"
            ),
            last_restore_regular_backup_recovery_point_at=_state_str(
                state, "last_restore_regular_backup_recovery_point_at"
            ),
            last_restore_failure_reason=_state_str(
                state, "last_restore_failure_reason"
            ),
            failures=_parse_failures(state.get("failures")),
            conflicts=_parse_conflicts(state.get("conflicts")),
        )

    def _collect_tombstones(self, created_iso: str) -> list[TombstoneRecord]:
        projector = SnapshotProjector(self._store)
        records: dict[tuple[str, str], TombstoneRecord] = {}
        for snapshot_record in projector.load_snapshot():
            if not snapshot_record.tombstone:
                continue
            record = TombstoneRecord(
                entity_type=snapshot_record.entity_type,
                entity_id=snapshot_record.entity_id,
                version=snapshot_record.entity_version,
                deleted_at=snapshot_record.updated_at,
            )
            records[(record.entity_type, record.entity_id)] = record
        if self._tombstone_sink is not None:
            for entity_type, entity_id in self._tombstone_sink.existing_tombstones():
                key = (entity_type, entity_id)
                if key not in records:
                    records[key] = TombstoneRecord(
                        entity_type=entity_type,
                        entity_id=entity_id,
                        version=0,
                        deleted_at=created_iso,
                    )
        return sorted(
            records.values(),
            key=lambda record: (
                record.entity_type,
                record.entity_id,
                record.version,
                record.deleted_at,
            ),
        )

    def _check_artifact_size(self, path: Path) -> None:
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise BackupError("artifact_write_failed") from exc
        if size > self._policy.max_artifact_bytes:
            raise BackupError("artifact_too_large")

    def _prune_backups(self, *, now: datetime, keep_id: str) -> tuple[str, ...]:
        try:
            entries = [
                entry
                for entry in self._backup_root.iterdir()
                if entry.is_dir()
                and not entry.is_symlink()
                and BACKUP_ID_PATTERN.fullmatch(entry.name)
            ]
        except OSError as exc:
            raise BackupError("backup_root_unavailable") from exc
        ranked: list[tuple[datetime, str, Path]] = []
        for entry in entries:
            created = self._backup_created_at(entry)
            ranked.append((created, entry.name, entry))
        ranked.sort(key=lambda item: (item[0], item[1]), reverse=True)
        keep_ids = {
            name for _created, name, _path in ranked[: self._policy.retention_count]
        }
        pruned: list[str] = []
        for created, name, path in ranked:
            if name == keep_id:
                continue
            age_seconds = (now - created).total_seconds()
            too_old = age_seconds > self._policy.retention_days * 86400
            if name in keep_ids and not too_old:
                continue
            resolved_root = self._backup_root.resolve(strict=False)
            try:
                if path.resolve(strict=False).parent != resolved_root:
                    continue
                shutil.rmtree(path)
            except OSError:
                continue
            pruned.append(name)
        return tuple(pruned)

    def _backup_created_at(self, backup_dir: Path) -> datetime:
        try:
            manifest = _read_manifest_from_dir(
                self._backup_cipher, backup_dir, expected_backup_id=backup_dir.name
            )
            parsed = parse_iso(manifest.created_at)
            if parsed is not None:
                return parsed
        except EmergencyError:
            pass
        try:
            return datetime.fromtimestamp(backup_dir.stat().st_mtime, UTC)
        except OSError:
            return datetime.now(UTC)

    def _upload_offsite(
        self, backup_id: str, backup_dir: Path, created_iso: str
    ) -> OffsiteStatus:
        if not self._policy.offsite_enabled:
            return "disabled"
        if self._offsite_sink is None:
            self._record_failure("backup_offsite", "offsite_unconfigured", created_iso)
            return "failed"
        try:
            uploaded = self._offsite_sink.upload(backup_id, backup_dir)
        except Exception:  # noqa: BLE001 - local backup stays valid
            uploaded = False
        if uploaded:
            return "uploaded"
        self._record_failure("backup_offsite", "offsite_upload_failed", created_iso)
        return "failed"

    def _record_backup_success(
        self,
        manifest: BackupManifest,
        offsite_status: OffsiteStatus,
        created_iso: str,
    ) -> None:
        state = _load_last_state(self._backup_root)
        state.update(
            {
                "last_backup_id": manifest.backup_id,
                "last_backup_at": created_iso,
                "last_backup_kind": manifest.kind,
                "last_backup_offsite_status": offsite_status,
                "last_backup_artifact_count": len(manifest.artifacts),
                "last_backup_tombstone_count": manifest.tombstone_count,
            }
        )
        _write_last_state(self._backup_root, state)

    def _record_failure(self, operation: str, reason: str, at: str) -> None:
        try:
            state = _load_last_state(self._backup_root)
            _append_state_record(
                state,
                "failures",
                {"operation": operation, "reason": reason, "at": at},
            )
            _write_last_state(self._backup_root, state)
        except BackupError, OSError, ValueError:
            return


class RestoreVerifier:
    """Verify and restore a regular backup into the emergency store."""

    def __init__(
        self,
        store: EmergencyStore,
        backup_cipher: EmergencyCipher,
        backup_root: Path | str,
        *,
        auth_restore_runner: AuthRestoreRunner,
        tombstone_sink: TombstoneSink,
        job_state: JobStateProvider,
        index_verifier: IndexVerifier,
        redis_rebuilder: RedisRebuilder,
        target: ReceiptStateProvider | None = None,
        boundary_verifier: BoundaryVerifier | None = None,
        cipher_provider: Callable[[], EmergencyCipher] | None = None,
        policy: BackupPolicy | None = None,
        clock: Callable[[], datetime] | None = None,
        chat_keys_ref: Path | str | None = None,
        emergency_keys_ref: Path | str | None = None,
        operation_lock: threading.Lock | None = None,
    ) -> None:
        if cipher_provider is not None and not callable(cipher_provider):
            raise TypeError("cipher_provider must be callable")
        self._store = store
        self._backup_cipher = backup_cipher
        self._backup_root = Path(backup_root)
        self._auth_restore_runner = auth_restore_runner
        self._tombstone_sink = tombstone_sink
        self._job_state = job_state
        self._index_verifier = index_verifier
        self._redis_rebuilder = redis_rebuilder
        self._target = target
        self._boundary_verifier = boundary_verifier
        self._cipher_provider = cipher_provider
        self._policy = policy or BackupPolicy()
        self._clock = clock or (lambda: datetime.now(UTC))
        self._lock = operation_lock if operation_lock is not None else threading.Lock()
        self._pre_restore_path: Path | None = None
        self._restore_pending = False
        validate_local_filesystem(self._backup_root)
        if self._backup_root.is_symlink():
            raise PermissionDeniedError("backup root must not be a symlink")
        _validate_key_custody(
            backup_cipher,
            self._backup_root,
            chat_keys_ref=chat_keys_ref,
            emergency_keys_ref=emergency_keys_ref,
        )

    def verify_and_restore(
        self,
        backup_id: str,
        *,
        owner_id: str | UUID,
        trace_id: str | UUID,
        expected_secret_generation: int | None = None,
        now: datetime | None = None,
    ) -> RestoreReport:
        if isinstance(owner_id, UUID):
            owner_id = str(owner_id)
        if isinstance(trace_id, UUID):
            trace_id = str(trace_id)
        if not isinstance(owner_id, str) or not owner_id.strip():
            raise ValueError("owner_id must not be empty")
        if not isinstance(trace_id, str) or not trace_id.strip():
            raise ValueError("trace_id must not be empty")
        if expected_secret_generation is not None and (
            isinstance(expected_secret_generation, bool)
            or not isinstance(expected_secret_generation, int)
            or expected_secret_generation < 0
        ):
            raise ValueError(
                "expected_secret_generation must be a non-negative integer"
            )
        started_at = _as_utc(self._clock())
        preserve_pre_restore = False
        try:
            with self._lock:
                try:
                    return self._verify(
                        backup_id,
                        owner_id=owner_id,
                        trace_id=trace_id,
                        expected_secret_generation=expected_secret_generation,
                        started_at=started_at,
                        now=now,
                    )
                except BaseException:
                    try:
                        self._rollback_pending_restore()
                    except BaseException:
                        # The live store could not be rolled back: keep the
                        # pre-restore copy on disk for manual recovery instead
                        # of deleting the last known-good state in `finally`.
                        preserve_pre_restore = True
                        raise
                    raise
                finally:
                    if preserve_pre_restore:
                        self._pre_restore_path = None
                        self._restore_pending = False
                    else:
                        self._cleanup_pre_restore()
        except EmergencyError as exc:
            completed_at = _as_utc(now if now is not None else self._clock())
            self._record_restore_failure(backup_id, _safe_reason(exc), completed_at)
            raise

    def _current_cipher(self) -> EmergencyCipher:
        if self._cipher_provider is not None:
            return self._cipher_provider()
        return self._backup_cipher

    def _rollback_pending_restore(self) -> None:
        path = self._pre_restore_path
        if not self._restore_pending or path is None:
            return
        try:
            self._store.restore_from(path)
        except EmergencyError as exc:
            raise BackupError("restore_rollback_failed") from exc
        self._restore_pending = False

    def _cleanup_pre_restore(self) -> None:
        path = self._pre_restore_path
        self._pre_restore_path = None
        self._restore_pending = False
        if path is None:
            return
        for suffix in ("", "-wal", "-shm", "-journal"):
            with suppress(OSError):
                Path(f"{path}{suffix}").unlink()

    def _verify(
        self,
        backup_id: str,
        *,
        owner_id: str | UUID,
        trace_id: str | UUID,
        expected_secret_generation: int | None,
        started_at: datetime,
        now: datetime | None,
    ) -> RestoreReport:
        del owner_id, trace_id
        if not isinstance(backup_id, str) or not BACKUP_ID_PATTERN.fullmatch(backup_id):
            raise BackupIntegrityError("invalid_backup_id")
        validate_local_filesystem(self._backup_root)
        backup_dir = self._backup_root / backup_id
        if backup_dir.is_symlink() or not backup_dir.is_dir():
            raise BackupError("backup_not_found")

        cipher = self._current_cipher()
        manifest = _read_manifest_from_dir(
            cipher, backup_dir, expected_backup_id=backup_id
        )
        if manifest.emergency_schema_version != EMERGENCY_SCHEMA_VERSION:
            raise SchemaMismatchError("emergency schema version does not match")
        auth_schema_version = manifest.auth.get("schema_version")
        if isinstance(auth_schema_version, bool) or not isinstance(
            auth_schema_version, int
        ):
            raise BackupIntegrityError("auth_manifest_invalid")
        if auth_schema_version != AUTH_BACKUP_SCHEMA_VERSION:
            raise SchemaMismatchError("auth schema version does not match")

        self._verify_artifacts(backup_dir, manifest)
        self._verify_asset_manifest(backup_dir, manifest)
        self._verify_postgres_export(backup_dir, manifest, cipher)

        checks: dict[str, str] = {
            "manifest": "ok",
            "artifacts": "ok",
            "schema": "ok",
            "emergency_store": "pending",
            "auth": "pending",
            "config": "pending",
            "indexes": "pending",
            "jobs": "pending",
            "tombstones": "pending",
            "effects": "pending",
            "redis": "pending",
            "boundary": "pending",
        }
        reasons: list[str] = []
        conflicts: list[RestoreConflict] = []
        unknown_effects: list[UnknownEffect] = []
        auth_guard_active = False
        tombstone_report = TombstoneReport()
        blocked_completed = 0

        live_meta = self._store.read_meta()
        live_epoch = _meta_nonneg_int(live_meta, "owner_epoch", 0)
        live_sequence = _meta_nonneg_int(live_meta, "journal_sequence", 0)
        pre_restore_path = self._store.db_path.with_name(
            f".{self._store.db_path.name}.pre-restore-{secrets.token_hex(8)}.sqlite"
        )
        self._store.backup_to(pre_restore_path)
        self._pre_restore_path = pre_restore_path
        self._restore_pending = True
        restored_meta = self._store.restore_from(backup_dir / ARTIFACT_EMERGENCY_SQLITE)
        if (
            restored_meta.get("key_id") != manifest.emergency_key_id
            or restored_meta.get("schema_version") != manifest.emergency_schema_version
        ):
            checks["emergency_store"] = "failed"
            reasons.append("emergency_store_mismatch")
        else:
            checks["emergency_store"] = "ok"

        try:
            auth_result = self._auth_restore_runner(dict(manifest.auth))
            guard = _auth_guard_active(auth_result)
            if guard is None:
                checks["auth"] = "failed"
                reasons.append("auth_restore_invalid")
            elif guard:
                auth_guard_active = True
                checks["auth"] = "failed"
                reasons.append("restore_guard_active")
            else:
                checks["auth"] = "ok"
        except Exception:  # noqa: BLE001 - restore checks fail closed
            checks["auth"] = "failed"
            reasons.append("auth_restore_failed")

        try:
            config_payload = _decrypt_artifact(
                cipher,
                backup_id,
                ARTIFACT_CONFIG_EXPORT,
                (backup_dir / ARTIFACT_CONFIG_EXPORT).read_bytes(),
                expected_key_id=manifest.backup_key_id,
                expected_key_version=manifest.backup_key_version,
            )
            _check_forbidden_config_keys(config_payload)
            config_generation = _extract_secret_generation(config_payload)
            if config_generation != manifest.secret_generation or (
                expected_secret_generation is not None
                and manifest.secret_generation != expected_secret_generation
            ):
                checks["config"] = "failed"
                reasons.append("secret_generation_mismatch")
            else:
                checks["config"] = "ok"
        except KeyCustodyError:
            checks["config"] = "failed"
            reasons.append("forbidden_config_key")
        except Exception:  # noqa: BLE001 - restore checks fail closed
            checks["config"] = "failed"
            reasons.append("config_verification_failed")

        try:
            if bool(self._index_verifier.verify()):
                checks["indexes"] = "ok"
            else:
                checks["indexes"] = "failed"
                reasons.append("index_verification_failed")
        except Exception:  # noqa: BLE001 - restore checks fail closed
            checks["indexes"] = "failed"
            reasons.append("index_verification_failed")

        try:
            raw_blocked = self._job_state.block_completed()
            if (
                isinstance(raw_blocked, bool)
                or not isinstance(raw_blocked, int)
                or raw_blocked < 0
            ):
                raise ValueError("invalid blocked count")
            blocked_completed = raw_blocked
            job_summary = _normalize_job_counts(self._job_state.summarize())
            if job_summary != _normalize_job_counts(manifest.job_counts):
                checks["jobs"] = "failed"
                reasons.append("job_state_mismatch")
            else:
                checks["jobs"] = "ok"
        except Exception:  # noqa: BLE001 - restore checks fail closed
            checks["jobs"] = "failed"
            reasons.append("job_state_unavailable")

        try:
            tombstone_payload = _decrypt_artifact(
                cipher,
                backup_id,
                ARTIFACT_TOMBSTONES,
                (backup_dir / ARTIFACT_TOMBSTONES).read_bytes(),
                expected_key_id=manifest.backup_key_id,
                expected_key_version=manifest.backup_key_version,
            )
            tombstone_records = _parse_tombstone_records(tombstone_payload)
            if (
                len(tombstone_records) != manifest.tombstone_count
                or tombstone_digest(tombstone_records) != manifest.tombstone_digest
            ):
                checks["tombstones"] = "failed"
                reasons.append("tombstone_manifest_mismatch")
            else:
                tombstone_report = TombstoneReapplier(self._tombstone_sink).reapply(
                    tombstone_records
                )
                if tombstone_report.conflict > 0:
                    checks["tombstones"] = "failed"
                    reasons.append("tombstone_conflict")
                    for _ in range(tombstone_report.conflict):
                        conflicts.append(
                            RestoreConflict(
                                entity_type="tombstone",
                                entity_id="",
                                reason="tombstone_conflict",
                            )
                        )
                else:
                    checks["tombstones"] = "ok"
        except Exception:  # noqa: BLE001 - restore checks fail closed
            checks["tombstones"] = "failed"
            reasons.append("tombstone_reapply_failed")

        try:
            journal = EmergencyJournal(self._store)
            sequence = _meta_nonneg_int(restored_meta, "journal_sequence", 0)
            entries = journal.entries_through(sequence)
            for entry in entries:
                if entry.action not in ("ack", "receipt"):
                    continue
                state: object = "unknown"
                if self._target is not None:
                    state = self._target.receipt_state(entry)
                if state == "completed":
                    continue
                if state == "not_started":
                    continue
                unknown_effects.append(
                    UnknownEffect(
                        sequence=entry.sequence,
                        operation_id=entry.operation_id,
                        entity_type=entry.entity_type,
                        entity_id=entry.entity_id,
                        action=entry.action,
                    )
                )
            if unknown_effects:
                checks["effects"] = "failed"
                reasons.append("unknown_effects")
            else:
                checks["effects"] = "ok"
        except Exception:  # noqa: BLE001 - restore checks fail closed
            checks["effects"] = "failed"
            reasons.append("effects_verification_failed")

        try:
            if bool(self._redis_rebuilder.rebuild()):
                checks["redis"] = "ok"
            else:
                checks["redis"] = "failed"
                reasons.append("redis_rebuild_failed")
        except Exception:  # noqa: BLE001 - restore checks fail closed
            checks["redis"] = "failed"
            reasons.append("redis_rebuild_failed")

        if self._boundary_verifier is None:
            checks["boundary"] = "unconfigured"
        else:
            try:
                boundary_ok = bool(
                    self._boundary_verifier.verify(manifest, restored_meta)
                )
                if boundary_ok:
                    checks["boundary"] = "ok"
                else:
                    checks["boundary"] = "failed"
                    reasons.append("boundary_verification_failed")
            except Exception:  # noqa: BLE001 - restore checks fail closed
                checks["boundary"] = "failed"
                reasons.append("boundary_verification_failed")

        required_ok = all(checks.get(name) == "ok" for name in _REQUIRED_RESTORE_CHECKS)
        transition_ready = (
            required_ok
            and checks.get("boundary") != "failed"
            and len(conflicts) == 0
            and len(unknown_effects) == 0
        )
        if transition_ready:
            restored_epoch = _meta_nonneg_int(restored_meta, "owner_epoch", 0)
            restored_sequence = _meta_nonneg_int(restored_meta, "journal_sequence", 0)
            restored_meta = self._store.update_meta(
                owner_epoch=max(restored_epoch, live_epoch + 1),
                journal_sequence=max(restored_sequence, live_sequence),
            )
            self._restore_pending = False
        else:
            self._store.restore_from(pre_restore_path)
            self._restore_pending = False
        # Sample the completion time only after restore verification and any
        # rollback work has finished so measured_rto_seconds is a real duration.
        completed_at = _as_utc(now if now is not None else self._clock())
        failure_reason = reasons[0] if reasons else None
        snapshot_recovery_point = _meta_optional_str(restored_meta, "last_snapshot_at")
        if snapshot_recovery_point is None:
            snapshot_recovery_point = manifest.snapshot_at
        regular_recovery_point = manifest.created_at
        measured_rpo = _seconds_between(regular_recovery_point, completed_at)
        measured_rto = max(0.0, (completed_at - started_at).total_seconds())
        loss_window = _seconds_between(regular_recovery_point, started_at)

        report = RestoreReport(
            backup_id=backup_id,
            status="completed" if transition_ready else "blocked",
            transition_ready=transition_ready,
            checks=checks,
            failure_reason=failure_reason,
            failure_reasons=tuple(reasons),
            manifest=manifest,
            restored_meta=restored_meta,
            auth_restore_guard_active=auth_guard_active,
            tombstone_report=tombstone_report,
            conflicts=tuple(conflicts),
            unknown_effects=tuple(unknown_effects),
            blocked_completed_effects=blocked_completed,
            snapshot_recovery_point_at=snapshot_recovery_point,
            regular_backup_recovery_point_at=regular_recovery_point,
            measured_rpo_seconds=measured_rpo,
            measured_rto_seconds=measured_rto,
            loss_window_seconds=loss_window,
            started_at=started_at,
            completed_at=completed_at,
        )
        self._record_restore_success(report, completed_at)
        return report

    def _verify_artifacts(self, backup_dir: Path, manifest: BackupManifest) -> None:
        for required in BACKUP_ARTIFACT_NAMES:
            if required not in manifest.artifacts:
                raise BackupIntegrityError("artifact_missing")
        for name, ref in manifest.artifacts.items():
            if not _ARTIFACT_NAME_PATTERN.fullmatch(name):
                raise BackupIntegrityError("invalid_artifact_name")
            path = backup_dir / name
            if path.is_symlink() or not path.is_file():
                raise BackupIntegrityError("artifact_missing")
            if ref.size_bytes > self._policy.max_artifact_bytes:
                raise BackupIntegrityError("artifact_too_large")
            try:
                size = path.stat().st_size
            except OSError as exc:
                raise BackupIntegrityError("artifact_unreadable") from exc
            if size != ref.size_bytes:
                raise BackupIntegrityError("artifact_size_mismatch")
            if not hmac.compare_digest(_file_sha256(path), ref.sha256):
                raise BackupIntegrityError("artifact_checksum_mismatch")

    def _verify_asset_manifest(
        self, backup_dir: Path, manifest: BackupManifest
    ) -> None:
        try:
            assets_bytes = (backup_dir / ARTIFACT_ASSETS).read_bytes()
        except OSError as exc:
            raise BackupIntegrityError("asset_manifest_unreadable") from exc
        if not hmac.compare_digest(
            _sha256_hex(assets_bytes), manifest.asset_manifest_sha256
        ):
            raise BackupIntegrityError("asset_manifest_mismatch")
        try:
            raw = json.loads(assets_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise BackupIntegrityError("asset_manifest_invalid") from exc
        if not isinstance(raw, list):
            raise BackupIntegrityError("asset_manifest_invalid")
        entries = _validate_asset_entries(raw)
        if len(entries) != manifest.asset_count:
            raise BackupIntegrityError("asset_manifest_mismatch")

    def _verify_postgres_export(
        self,
        backup_dir: Path,
        manifest: BackupManifest,
        cipher: EmergencyCipher,
    ) -> None:
        try:
            data = (backup_dir / ARTIFACT_POSTGRES_EXPORT).read_bytes()
        except OSError as exc:
            raise BackupIntegrityError("artifact_unreadable") from exc
        payload = _decrypt_artifact(
            cipher,
            manifest.backup_id,
            ARTIFACT_POSTGRES_EXPORT,
            data,
            expected_key_id=manifest.backup_key_id,
            expected_key_version=manifest.backup_key_version,
        )
        if (
            payload.get("artifact") != "pg_export"
            or payload.get("encoding") != "base64"
        ):
            raise BackupIntegrityError("pg_export_invalid")
        encoded = payload.get("data")
        raw_sha = payload.get("raw_sha256")
        if not isinstance(encoded, str) or not isinstance(raw_sha, str):
            raise BackupIntegrityError("pg_export_invalid")
        try:
            raw_bytes = base64.b64decode(encoded, validate=True)
        except ValueError as exc:
            raise BackupIntegrityError("pg_export_invalid") from exc
        if not hmac.compare_digest(_sha256_hex(raw_bytes), raw_sha):
            raise BackupIntegrityError("pg_export_checksum_mismatch")
        try:
            decoded = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
            raise BackupIntegrityError("pg_export_invalid") from exc
        if not isinstance(decoded, (dict, list)):
            raise BackupIntegrityError("pg_export_invalid")

    def _record_restore_success(
        self, report: RestoreReport, completed_at: datetime
    ) -> None:
        state = _load_last_state(self._backup_root)
        state.update(
            {
                "last_restore_backup_id": report.backup_id,
                "last_restore_at": to_iso(completed_at),
                "last_restore_transition_ready": report.transition_ready,
                "last_restore_measured_rpo_seconds": report.measured_rpo_seconds,
                "last_restore_measured_rto_seconds": report.measured_rto_seconds,
                "last_restore_loss_window_seconds": report.loss_window_seconds,
                "last_restore_snapshot_recovery_point_at": (
                    report.snapshot_recovery_point_at
                ),
                "last_restore_regular_backup_recovery_point_at": (
                    report.regular_backup_recovery_point_at
                ),
                "last_restore_failure_reason": report.failure_reason,
            }
        )
        if report.failure_reason is not None:
            _append_state_record(
                state,
                "failures",
                {
                    "operation": "restore",
                    "reason": report.failure_reason,
                    "at": to_iso(completed_at),
                },
            )
        if report.conflicts:
            _append_state_record(
                state,
                "conflicts",
                {
                    "operation": "restore_tombstone",
                    "reason": "tombstone_conflict",
                    "at": to_iso(completed_at),
                    "count": len(report.conflicts),
                },
            )
        _write_last_state(self._backup_root, state)

    def _record_restore_failure(
        self, backup_id: str, reason: str, completed_at: datetime
    ) -> None:
        try:
            state = _load_last_state(self._backup_root)
            state.update(
                {
                    "last_restore_backup_id": backup_id,
                    "last_restore_at": to_iso(completed_at),
                    "last_restore_transition_ready": False,
                    "last_restore_failure_reason": reason,
                }
            )
            _append_state_record(
                state,
                "failures",
                {
                    "operation": "restore",
                    "reason": reason,
                    "at": to_iso(completed_at),
                },
            )
            _write_last_state(self._backup_root, state)
        except BackupError, OSError, ValueError:
            return


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _require_positive_int(value: object, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")


def _require_nonneg_int(value: object, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")


def _expect_str(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    return value


def _expect_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an integer")
    return value


def _expect_nonneg_int(value: object, name: str) -> int:
    parsed = _expect_int(value, name)
    if parsed < 0:
        raise ValueError(f"{name} must be non-negative")
    return parsed


def _expect_sha256(value: object) -> str:
    text = _expect_str(value, "sha256")
    if not _SHA256_PATTERN.fullmatch(text):
        raise ValueError("sha256 is invalid")
    return text


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _json_bytes(payload: object) -> bytes:
    try:
        return json.dumps(
            payload,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise BackupError("payload_not_serializable") from exc


def _jsonify(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime):
        return to_iso(value)
    if isinstance(value, UUID):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return {
            item.name: _jsonify(getattr(value, item.name)) for item in fields(value)
        }
    if isinstance(value, Mapping):
        return {str(key): _jsonify(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonify(item) for item in value]
    raise BackupError("value_not_serializable")


def _normalize_json_value(value: object) -> object:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        normalized: dict[str, object] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise BackupError("config_export_invalid")
            normalized[key] = _normalize_json_value(item)
        return normalized
    if isinstance(value, (list, tuple)):
        return [_normalize_json_value(item) for item in value]
    raise BackupError("config_export_invalid")


def _normalize_json_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    normalized = _normalize_json_value(value)
    if not isinstance(normalized, dict):
        raise BackupError("config_export_invalid")
    return normalized


def _check_forbidden_config_keys(value: object) -> None:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if isinstance(key, str) and key.lower() in FORBIDDEN_PAYLOAD_KEYS:
                raise KeyCustodyError("forbidden_config_key")
            _check_forbidden_config_keys(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_forbidden_config_keys(item)


def _extract_secret_generation(config: Mapping[str, Any]) -> int:
    if "secret_generation" in config:
        value = config["secret_generation"]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("secret_generation is invalid")
        return value
    secrets_section = config.get("secrets")
    if isinstance(secrets_section, Mapping):
        value = secrets_section.get("generation")
        if value is not None:
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError("secret_generation is invalid")
            return value
    return 0


def _validate_asset_entry(entry: object) -> AssetEntry:
    if isinstance(entry, AssetEntry):
        asset_id = entry.asset_id
        kind = entry.kind
        sha256 = entry.sha256
        size_bytes = entry.size_bytes
    elif isinstance(entry, Mapping):
        asset_id = entry.get("asset_id")
        kind = entry.get("kind")
        sha256 = entry.get("sha256")
        size_bytes = entry.get("size_bytes")
    else:
        raise BackupIntegrityError("asset_entry_invalid")
    if not isinstance(asset_id, str) or not asset_id:
        raise BackupIntegrityError("asset_entry_invalid")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", asset_id):
        raise BackupIntegrityError("asset_path_invalid")
    lowered = asset_id.lower()
    if ".." in lowered or lowered.startswith("."):
        raise BackupIntegrityError("asset_path_invalid")
    if any(marker in lowered for marker in _SECRET_ASSET_MARKERS) or lowered.endswith(
        _SECRET_ASSET_SUFFIXES
    ):
        raise BackupIntegrityError("asset_secret_filename")
    if not isinstance(kind, str) or kind not in ALLOWED_ASSET_KINDS:
        raise BackupIntegrityError("disallowed_asset_kind")
    if not isinstance(sha256, str) or not _SHA256_PATTERN.fullmatch(sha256):
        raise BackupIntegrityError("asset_entry_invalid")
    if (
        isinstance(size_bytes, bool)
        or not isinstance(size_bytes, int)
        or size_bytes < 0
    ):
        raise BackupIntegrityError("asset_entry_invalid")
    return AssetEntry(
        asset_id=asset_id,
        kind=kind,
        sha256=sha256,
        size_bytes=size_bytes,
    )


def _validate_asset_entries(entries: object) -> list[AssetEntry]:
    if not isinstance(entries, Sequence) or isinstance(entries, (str, bytes)):
        raise BackupIntegrityError("asset_manifest_invalid")
    validated: list[AssetEntry] = []
    seen: set[str] = set()
    for item in entries:
        entry = _validate_asset_entry(item)
        if entry.asset_id in seen:
            raise BackupIntegrityError("duplicate_asset_id")
        seen.add(entry.asset_id)
        validated.append(entry)
    validated.sort(key=lambda entry: (entry.asset_id, entry.kind))
    return validated


def _auth_manifest_to_dict(manifest: object) -> dict[str, Any]:
    try:
        if isinstance(manifest, Mapping) or (
            is_dataclass(manifest) and not isinstance(manifest, type)
        ):
            converted = _jsonify(manifest)
        else:
            attributes = getattr(manifest, "__dict__", None)
            if not isinstance(attributes, dict):
                raise BackupError("auth_manifest_invalid")
            converted = _jsonify(attributes)
    except BackupError as exc:
        if str(exc) == "auth_manifest_invalid":
            raise
        raise BackupError("auth_manifest_invalid") from exc
    if not isinstance(converted, dict):
        raise BackupError("auth_manifest_invalid")
    return converted


def _validate_auth_manifest(payload: Mapping[str, Any]) -> None:
    schema_version = payload.get("schema_version")
    if isinstance(schema_version, bool) or not isinstance(schema_version, int):
        raise BackupError("auth_manifest_invalid")
    if schema_version != AUTH_BACKUP_SCHEMA_VERSION:
        raise BackupError("auth_manifest_invalid")
    for key in ("revocation_high_water", "audit_row_count"):
        value = payload.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise BackupError("auth_manifest_invalid")
    revocations = payload.get("revocations", [])
    if not isinstance(revocations, list):
        raise BackupError("auth_manifest_invalid")
    revocation_count = payload.get("revocation_count", len(revocations))
    if (
        isinstance(revocation_count, bool)
        or not isinstance(revocation_count, int)
        or revocation_count < 0
    ):
        raise BackupError("auth_manifest_invalid")


def _auth_guard_active(result: object) -> bool | None:
    if isinstance(result, bool):
        return result
    if isinstance(result, Mapping):
        value = result.get("restore_guard_active")
        return value if isinstance(value, bool) else None
    value = getattr(result, "restore_guard_active", None)
    return value if isinstance(value, bool) else None


def _encrypt_artifact(
    cipher: EmergencyCipher,
    backup_id: str,
    artifact_name: str,
    payload: dict[str, Any],
) -> bytes:
    aad = backup_artifact_aad(backup_id, artifact_name)
    ciphertext, payload_sha256 = cipher.encrypt_json(payload, aad)
    envelope = {
        "key_id": cipher.key_id,
        "key_version": cipher.key_version,
        "payload_sha256": payload_sha256,
        "ciphertext_b64": base64.b64encode(ciphertext).decode("ascii"),
    }
    return _json_bytes(envelope)


def _parse_envelope(data: bytes) -> tuple[dict[str, Any], bytes]:
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise BackupIntegrityError("envelope_invalid") from exc
    if not isinstance(parsed, dict):
        raise BackupIntegrityError("envelope_invalid")
    key_id = parsed.get("key_id")
    key_version = parsed.get("key_version")
    payload_sha256 = parsed.get("payload_sha256")
    ciphertext_b64 = parsed.get("ciphertext_b64")
    if not isinstance(key_id, str) or not key_id:
        raise BackupIntegrityError("envelope_invalid")
    if (
        isinstance(key_version, bool)
        or not isinstance(key_version, int)
        or key_version <= 0
    ):
        raise BackupIntegrityError("envelope_invalid")
    if not isinstance(payload_sha256, str) or not _SHA256_PATTERN.fullmatch(
        payload_sha256
    ):
        raise BackupIntegrityError("envelope_invalid")
    if not isinstance(ciphertext_b64, str) or not ciphertext_b64:
        raise BackupIntegrityError("envelope_invalid")
    try:
        ciphertext = base64.b64decode(ciphertext_b64, validate=True)
    except ValueError as exc:
        raise BackupIntegrityError("envelope_invalid") from exc
    if not hmac.compare_digest(_sha256_hex(ciphertext), payload_sha256):
        raise BackupIntegrityError("payload_checksum_mismatch")
    return parsed, ciphertext


def _decrypt_artifact(
    cipher: EmergencyCipher,
    backup_id: str,
    artifact_name: str,
    data: bytes,
    *,
    expected_key_id: str | None = None,
    expected_key_version: int | None = None,
) -> dict[str, Any]:
    envelope, ciphertext = _parse_envelope(data)
    if expected_key_id is not None and envelope.get("key_id") != expected_key_id:
        raise BackupIntegrityError("artifact_key_mismatch")
    if (
        expected_key_version is not None
        and envelope.get("key_version") != expected_key_version
    ):
        raise BackupIntegrityError("artifact_key_mismatch")
    key_version = envelope.get("key_version")
    payload_sha256 = envelope.get("payload_sha256")
    if not isinstance(key_version, int) or not isinstance(payload_sha256, str):
        raise BackupIntegrityError("envelope_invalid")
    try:
        return cipher.decrypt_json(
            ciphertext,
            payload_sha256,
            backup_artifact_aad(backup_id, artifact_name),
            key_version=key_version,
        )
    except CorruptionDetected as exc:
        raise BackupIntegrityError("artifact_decrypt_failed") from exc
    except EmergencyError as exc:
        raise BackupIntegrityError("artifact_decrypt_failed") from exc


def _read_manifest_from_dir(
    cipher: EmergencyCipher,
    backup_dir: Path,
    *,
    expected_backup_id: str | None = None,
) -> BackupManifest:
    manifest_path = backup_dir / ARTIFACT_MANIFEST
    if manifest_path.is_symlink() or not manifest_path.is_file():
        raise BackupIntegrityError("manifest_missing")
    backup_id = expected_backup_id or backup_dir.name
    if not BACKUP_ID_PATTERN.fullmatch(backup_id):
        raise BackupIntegrityError("invalid_backup_id")
    try:
        data = manifest_path.read_bytes()
    except OSError as exc:
        raise BackupIntegrityError("manifest_unreadable") from exc
    envelope, _ciphertext = _parse_envelope(data)
    payload = _decrypt_artifact(
        cipher,
        backup_id,
        ARTIFACT_MANIFEST,
        data,
    )
    manifest = BackupManifest.from_dict(payload)
    if manifest.backup_id != backup_id:
        raise BackupIntegrityError("manifest_id_mismatch")
    if envelope.get("key_id") != manifest.backup_key_id:
        raise BackupIntegrityError("manifest_key_mismatch")
    if envelope.get("key_version") != manifest.backup_key_version:
        raise BackupIntegrityError("manifest_key_mismatch")
    return manifest


def _read_backup_key_ring(key_path: Path) -> dict[str, str]:
    try:
        raw = json.loads(key_path.read_bytes())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        raise KeyCustodyError("backup_key_ring_invalid") from exc
    if not isinstance(raw, dict) or not raw:
        raise KeyCustodyError("backup_key_ring_invalid")
    ring: dict[str, str] = {}
    for version, value in raw.items():
        if not isinstance(version, str) or not version.isdigit():
            raise KeyCustodyError("backup_key_ring_invalid")
        if int(version) <= 0 or not isinstance(value, str):
            raise KeyCustodyError("backup_key_ring_invalid")
        try:
            decoded = base64.b64decode(value, validate=True)
        except ValueError as exc:
            raise KeyCustodyError("backup_key_ring_invalid") from exc
        if len(decoded) != 32:
            raise KeyCustodyError("backup_key_ring_invalid")
        ring[version] = value
    return ring


def _validate_key_custody(
    backup_cipher: EmergencyCipher,
    backup_root: Path,
    *,
    chat_keys_ref: Path | str | None,
    emergency_keys_ref: Path | str | None,
) -> None:
    key_path = backup_cipher.key_path.resolve(strict=False)
    root = backup_root.resolve(strict=False)
    if chat_keys_ref is not None and _same_path(key_path, Path(chat_keys_ref)):
        raise KeyCustodyError("backup_key_matches_chat_keys")
    if emergency_keys_ref is not None and _same_path(
        key_path, Path(emergency_keys_ref)
    ):
        raise KeyCustodyError("backup_key_matches_emergency_keys")
    try:
        inside_root = key_path.is_relative_to(root)
    except ValueError:
        inside_root = False
    if inside_root:
        raise KeyCustodyError("backup_key_inside_backup_root")


def _same_path(left: Path, right: Path) -> bool:
    left_resolved = left.resolve(strict=False)
    right_resolved = right.resolve(strict=False)
    return os.path.normcase(str(left_resolved)) == os.path.normcase(str(right_resolved))


def _new_backup_id(created: datetime) -> str:
    return f"bkp-{created:%Y%m%d%H%M%S}-{secrets.token_hex(4)}"


def _ensure_directory(path: Path) -> None:
    if path.is_symlink():
        raise PermissionDeniedError("backup directory must not be a symlink")
    existed = path.exists()
    try:
        path.mkdir(parents=True, mode=0o700, exist_ok=True)
    except OSError as exc:
        raise BackupError("backup_root_unavailable") from exc
    if not path.is_dir():
        raise BackupError("backup_root_unavailable")
    if not existed and os.name != "nt":
        with suppress(OSError):
            os.chmod(path, 0o700)


def _create_private_directory(path: Path) -> None:
    try:
        path.mkdir(mode=0o700)
    except OSError as exc:
        raise BackupError("backup_staging_failed") from exc
    if os.name != "nt":
        with suppress(OSError):
            os.chmod(path, 0o700)


def _write_private_file(path: Path, data: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    try:
        fd = os.open(path, flags, 0o600)
    except OSError as exc:
        raise BackupError("artifact_write_failed") from exc
    try:
        if os.name != "nt":
            with suppress(OSError):
                os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError as exc:
        raise BackupError("artifact_write_failed") from exc
    finally:
        if fd >= 0:
            with suppress(OSError):
                os.close(fd)


def _atomic_write_private(path: Path, data: bytes) -> None:
    temp_path = path.parent / f".{path.name}.{secrets.token_hex(8)}.tmp"
    try:
        _write_private_file(temp_path, data)
        if os.name != "nt":
            with suppress(OSError):
                os.chmod(temp_path, 0o600)
        os.replace(temp_path, path)
        if os.name != "nt":
            with suppress(OSError):
                os.chmod(path, 0o600)
        _fsync_directory(path.parent)
    except OSError as exc:
        with suppress(OSError):
            temp_path.unlink()
        raise BackupError("state_write_failed") from exc
    except BackupError:
        with suppress(OSError):
            temp_path.unlink()
        raise


def _fsync_directory(directory: Path) -> None:
    if os.name == "nt":
        return
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        with suppress(OSError):
            os.fsync(fd)
    finally:
        with suppress(OSError):
            os.close(fd)


def _artifact_ref(path: Path) -> ArtifactRef:
    try:
        size = path.stat().st_size
        sha = _file_sha256(path)
    except OSError as exc:
        raise BackupError("artifact_unreadable") from exc
    return ArtifactRef(sha256=sha, size_bytes=size)


def _load_last_state(backup_root: Path) -> dict[str, Any]:
    path = backup_root / "last.json"
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_bytes())
    except OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError:
        return {}
    if not isinstance(raw, dict):
        return {}
    return dict(raw)


def _write_last_state(backup_root: Path, state: Mapping[str, Any]) -> None:
    _ensure_directory(backup_root)
    _atomic_write_private(backup_root / "last.json", _json_bytes(state))


def _append_state_record(
    state: dict[str, Any], key: str, record: Mapping[str, Any]
) -> None:
    existing = state.get(key)
    items = list(existing) if isinstance(existing, list) else []
    items.append(dict(record))
    state[key] = items[-_MAX_STATE_RECORDS:]


def _state_str(state: Mapping[str, Any], key: str) -> str | None:
    value = state.get(key)
    return value if isinstance(value, str) else None


def _state_int(state: Mapping[str, Any], key: str, default: int) -> int:
    value = state.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


def _state_float(state: Mapping[str, Any], key: str) -> float | None:
    value = state.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _state_bool(state: Mapping[str, Any], key: str) -> bool | None:
    value = state.get(key)
    return value if isinstance(value, bool) else None


def _parse_failures(raw: object) -> tuple[BackupFailureRecord, ...]:
    if not isinstance(raw, list):
        return ()
    records: list[BackupFailureRecord] = []
    for item in raw[:_MAX_STATE_RECORDS]:
        if not isinstance(item, Mapping):
            continue
        operation = item.get("operation")
        reason = item.get("reason")
        at = item.get("at")
        if not isinstance(operation, str) or not isinstance(reason, str):
            continue
        records.append(
            BackupFailureRecord(
                operation=operation,
                reason=reason,
                at=at if isinstance(at, str) else None,
            )
        )
    return tuple(records)


def _parse_conflicts(raw: object) -> tuple[BackupConflictRecord, ...]:
    if not isinstance(raw, list):
        return ()
    records: list[BackupConflictRecord] = []
    for item in raw[:_MAX_STATE_RECORDS]:
        if not isinstance(item, Mapping):
            continue
        operation = item.get("operation")
        reason = item.get("reason")
        at = item.get("at")
        count = item.get("count", 1)
        if not isinstance(operation, str) or not isinstance(reason, str):
            continue
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            count = 1
        records.append(
            BackupConflictRecord(
                operation=operation,
                reason=reason,
                at=at if isinstance(at, str) else None,
                count=count,
            )
        )
    return tuple(records)


def _parse_tombstone_records(payload: Mapping[str, Any]) -> list[TombstoneRecord]:
    raw = payload.get("tombstones")
    if not isinstance(raw, list):
        raise BackupIntegrityError("tombstone_payload_invalid")
    records: list[TombstoneRecord] = []
    seen: set[tuple[str, str]] = set()
    for item in raw:
        if not isinstance(item, Mapping):
            raise BackupIntegrityError("tombstone_payload_invalid")
        entity_type = item.get("entity_type")
        entity_id = item.get("entity_id")
        version = item.get("version")
        deleted_at = item.get("deleted_at")
        if (
            not isinstance(entity_type, str)
            or not entity_type
            or not isinstance(entity_id, str)
            or not entity_id
            or isinstance(version, bool)
            or not isinstance(version, int)
            or version < 0
            or not isinstance(deleted_at, str)
            or not deleted_at
        ):
            raise BackupIntegrityError("tombstone_payload_invalid")
        key = (entity_type, entity_id)
        if key in seen:
            raise BackupIntegrityError("tombstone_payload_invalid")
        seen.add(key)
        records.append(
            TombstoneRecord(
                entity_type=entity_type,
                entity_id=entity_id,
                version=version,
                deleted_at=deleted_at,
            )
        )
    return records


def _meta_nonneg_int(meta: Mapping[str, Any], key: str, default: int) -> int:
    value = meta.get(key, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BackupError("emergency_meta_invalid")
    return value


def _meta_optional_str(meta: Mapping[str, Any], key: str) -> str | None:
    value = meta.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise BackupError("emergency_meta_invalid")
    return value


def _meta_str(meta: Mapping[str, Any], key: str, default: str) -> str:
    value = meta.get(key, default)
    if not isinstance(value, str) or not value:
        raise BackupError("emergency_meta_invalid")
    return value


def _normalize_job_counts(raw: object) -> dict[str, int]:
    if not isinstance(raw, Mapping):
        raise TypeError("job counts must be a mapping")
    normalized: dict[str, int] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key:
            raise ValueError("job count key is invalid")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError("job count value is invalid")
        normalized[key] = value
    return normalized


def _seconds_between(earlier_iso: str | None, later: datetime) -> float:
    if earlier_iso is None:
        return 0.0
    try:
        earlier = parse_iso(earlier_iso)
    except ValueError:
        return 0.0
    if earlier is None:
        return 0.0
    return max(0.0, (later - earlier).total_seconds())


def _safe_reason(exc: BaseException) -> str:
    if isinstance(exc, BackupError):
        message = str(exc)
        if _SAFE_REASON_PATTERN.fullmatch(message):
            return message
        return type(exc).__name__
    return type(exc).__name__
