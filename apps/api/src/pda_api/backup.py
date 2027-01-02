"""Encrypted backup status, creation and restore API (Issue #40).

Only bounded scalar fields from the local backup service and restore verifier
are exposed. File paths, encryption keys, secrets and user content are never
part of these views.
"""

import asyncio
import os
import re
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from contextlib import AbstractAsyncContextManager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol, cast
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from pda_persistence.auth_devices import RevocationRecord
from pda_persistence.auth_restore import (
    AuthBackupManifest,
    AuthRestoreResult,
    capture_auth_backup_manifest,
    verify_and_apply_auth_restore,
)
from pda_persistence.auth_store import NormalizedAuthTx
from pda_persistence.emergency import (
    AuthManifestProvider,
    AuthRestoreRunner,
    BackupConflictError,
    BackupError,
    BackupPolicy,
    BackupPolicyView,
    BackupResult,
    BackupService,
    BackupStatus,
    BoundaryVerifier,
    CallableRedisRebuilder,
    CharacterBoundaryVerifier,
    DictConfigExportProvider,
    EmergencyCipher,
    EmergencyError,
    EmergencyStore,
    KeyCustodyError,
    RedisRebuilder,
    ReplayTarget,
    RestoreReport,
    RestoreVerifier,
    SchemaMismatchError,
    SnapshotProjector,
    SqlAlchemyIndexVerifier,
    SqlAlchemyJobStateProvider,
    SqlAlchemyPostgresExporter,
    SqlAlchemyTombstoneSink,
    StaticAssetManifestProvider,
    TombstoneReapplier,
    parse_iso,
)

type Authorize = Callable[[Request], Awaitable[UUID]]

_SAFE_REASON_PATTERN = re.compile(r"^[a-z0-9_]{1,64}$")
_EMERGENCY_BLOCKING_MODES: frozenset[str] = frozenset(
    {"emergency", "read_only", "blocked", "recovering"}
)
_ARTIFACT_FAILURE_MARKERS: tuple[str, ...] = (
    "artifact",
    "asset_manifest",
    "pg_export",
    "envelope",
    "payload_checksum",
    "decrypt",
)


@dataclass(frozen=True, slots=True)
class BackupRuntime:
    """Runtime objects that make the backup and restore API active."""

    service: BackupService
    verifier: RestoreVerifier
    policy_view: BackupPolicyView
    reapplier: TombstoneReapplier | None = None


class _UnavailableAuthManifestProvider:
    """Fail-closed auth manifest provider until auth backup wiring is configured."""

    def capture(self) -> AuthBackupManifest:
        raise BackupError("auth_manifest_unavailable")


class _UnavailableAuthRestoreRunner:
    """Fail-closed auth restore runner that never reports a clean restore."""

    def __call__(self, auth_manifest: dict[str, Any]) -> object:
        del auth_manifest
        raise BackupError("auth_restore_unavailable")


class _FailClosedRedisRebuilder:
    """Fail-closed Redis rebuilder until a durable rebuild path is configured."""

    def rebuild(self) -> bool:
        return False


class AuthTransactionSource(Protocol):
    """Minimal auth service surface needed for backup manifest and restore."""

    def transaction(self) -> AbstractAsyncContextManager[NormalizedAuthTx]: ...


@dataclass(frozen=True, slots=True)
class _AuthRestoreInputs:
    known_high_water: int | None
    expected_audit_count: int | None
    expected_revocation_count: int | None
    revocations: list[RevocationRecord]


def _run_coroutine_sync[T](
    operation: Callable[[], Coroutine[Any, Any, T]],
    *,
    loop: asyncio.AbstractEventLoop | None = None,
    timeout: float | None = None,
) -> T:
    """Run an async operation from sync code on its owning loop when given."""
    if loop is None:
        return asyncio.run(operation())
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is loop:
        raise RuntimeError("cannot block on the running event loop")
    future = asyncio.run_coroutine_threadsafe(operation(), loop)
    try:
        return future.result(timeout=timeout)
    except TimeoutError:
        future.cancel()
        raise


def _optional_nonneg_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise BackupError("auth_restore_invalid")
    return value


def _manifest_revocation(item: object) -> RevocationRecord:
    if not isinstance(item, Mapping):
        raise BackupError("auth_restore_invalid")
    identifier = item.get("id")
    entity_type = item.get("entity_type")
    reason = item.get("reason")
    actor = item.get("actor")
    raw_revoked_at = item.get("revoked_at")
    if (
        isinstance(identifier, bool)
        or not isinstance(identifier, int)
        or identifier <= 0
        or not isinstance(entity_type, str)
        or not entity_type
        or not isinstance(reason, str)
        or not isinstance(actor, str)
        or not isinstance(raw_revoked_at, str)
    ):
        raise BackupError("auth_restore_invalid")
    try:
        revoked_at = parse_iso(raw_revoked_at)
        entity_id = UUID(str(item.get("entity_id")))
        trace_id = UUID(str(item.get("trace_id")))
    except (TypeError, ValueError) as exc:
        raise BackupError("auth_restore_invalid") from exc
    if revoked_at is None:
        raise BackupError("auth_restore_invalid")
    return RevocationRecord(
        id=identifier,
        entity_type=entity_type,
        entity_id=entity_id,
        revoked_at=revoked_at,
        reason=reason,
        actor=actor,
        trace_id=trace_id,
    )


def _auth_restore_inputs(manifest: Mapping[str, Any]) -> _AuthRestoreInputs:
    raw_revocations = manifest.get("revocations", [])
    if not isinstance(raw_revocations, list):
        raise BackupError("auth_restore_invalid")
    return _AuthRestoreInputs(
        known_high_water=_optional_nonneg_int(manifest.get("revocation_high_water")),
        expected_audit_count=_optional_nonneg_int(manifest.get("audit_row_count")),
        expected_revocation_count=_optional_nonneg_int(
            manifest.get("revocation_count")
        ),
        revocations=[_manifest_revocation(item) for item in raw_revocations],
    )


class AuthServiceManifestProvider:
    """Capture the normalized auth backup manifest via the auth service."""

    def __init__(
        self,
        auth: AuthTransactionSource,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
    ) -> None:
        self._auth = auth
        self._loop = loop

    def capture(self) -> AuthBackupManifest:
        try:
            return _run_coroutine_sync(self._capture, loop=self._loop)
        except BackupError:
            raise
        except Exception as exc:
            raise BackupError("auth_manifest_unavailable") from exc

    async def _capture(self) -> AuthBackupManifest:
        async with self._auth.transaction() as tx:
            return await capture_auth_backup_manifest(tx)


class AuthServiceRestoreRunner:
    """Verify and apply the normalized auth restore via the auth service."""

    def __init__(
        self,
        auth: AuthTransactionSource,
        *,
        loop: asyncio.AbstractEventLoop | None = None,
        actor: str = "backup_restore",
    ) -> None:
        if not actor:
            raise ValueError("actor must be a non-empty string")
        self._auth = auth
        self._loop = loop
        self._actor = actor

    def __call__(self, auth_manifest: dict[str, Any]) -> object:
        try:
            inputs = _auth_restore_inputs(auth_manifest)
            return _run_coroutine_sync(
                lambda: self._apply(inputs),
                loop=self._loop,
            )
        except BackupError:
            raise
        except Exception as exc:
            raise BackupError("auth_restore_unavailable") from exc

    async def _apply(self, inputs: _AuthRestoreInputs) -> AuthRestoreResult:
        async with self._auth.transaction() as tx:
            return await verify_and_apply_auth_restore(
                tx,
                known_high_water=inputs.known_high_water,
                external_revocations=inputs.revocations,
                expected_audit_count=inputs.expected_audit_count,
                expected_revocation_count=inputs.expected_revocation_count,
                now=datetime.now(UTC),
                trace_id=uuid4(),
                actor=self._actor,
            )


def build_auth_backup_wiring(
    auth: AuthTransactionSource,
    *,
    loop: asyncio.AbstractEventLoop | None = None,
) -> tuple[AuthManifestProvider, AuthRestoreRunner]:
    """Build sync auth manifest and restore adapters for the auth service."""
    return (
        AuthServiceManifestProvider(auth, loop=loop),
        AuthServiceRestoreRunner(auth, loop=loop),
    )


def build_redis_rebuilder(
    probe: Callable[[], Coroutine[Any, Any, bool]],
    *,
    loop: asyncio.AbstractEventLoop | None = None,
    configured: bool = True,
    timeout: float = 5.0,
) -> RedisRebuilder:
    """Build a sync Redis reachability check for restore verification.

    Redis is not part of the backup scope, so an unconfigured Redis passes the
    rebuild check. When configured, the async probe runs on its owning loop so
    worker threads never block the server event loop.
    """
    if timeout <= 0:
        raise ValueError("timeout must be positive")
    if not configured:
        return CallableRedisRebuilder(lambda: True)

    def rebuild() -> bool:
        try:
            return bool(_run_coroutine_sync(probe, loop=loop, timeout=timeout))
        except Exception:  # noqa: BLE001 - redis rebuild fails closed
            return False

    return CallableRedisRebuilder(rebuild)


def _normalized_path(path: Path) -> str:
    return os.path.normcase(str(Path(path).resolve(strict=False)))


def _validate_backup_key_custody(
    backup_key_path: Path,
    backup_root: Path,
    *,
    chat_keys_ref: Path | None,
    emergency_keys_ref: Path | None,
) -> None:
    if chat_keys_ref is not None and _normalized_path(
        backup_key_path
    ) == _normalized_path(chat_keys_ref):
        raise KeyCustodyError("backup_key_matches_chat_keys")
    if emergency_keys_ref is not None and _normalized_path(
        backup_key_path
    ) == _normalized_path(emergency_keys_ref):
        raise KeyCustodyError("backup_key_matches_emergency_keys")
    try:
        inside_root = (
            Path(backup_key_path)
            .resolve(strict=False)
            .is_relative_to(Path(backup_root).resolve(strict=False))
        )
    except ValueError:
        inside_root = False
    if inside_root:
        raise KeyCustodyError("backup_key_inside_backup_root")


def build_backup_runtime(
    *,
    store: EmergencyStore,
    projector: SnapshotProjector,
    backup_root: Path,
    backup_key_path: Path,
    postgres_dsn: str,
    chat_keys_ref: Path | None = None,
    emergency_keys_ref: Path | None = None,
    policy: BackupPolicy | None = None,
    replay_target: ReplayTarget | None = None,
    redis_rebuilder: RedisRebuilder | None = None,
    auth_manifest_provider: AuthManifestProvider | None = None,
    auth_restore_runner: AuthRestoreRunner | None = None,
    boundary_verifier: BoundaryVerifier | None = None,
) -> BackupRuntime:
    """Build the production backup/restore runtime with a separate key ring."""
    del projector  # Snapshot access stays inside the persistence layer.
    root = Path(backup_root)
    key_path = Path(backup_key_path)
    _validate_backup_key_custody(
        key_path,
        root,
        chat_keys_ref=chat_keys_ref,
        emergency_keys_ref=emergency_keys_ref,
    )
    key_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if os.name != "nt":
        with suppress(OSError):
            os.chmod(key_path.parent, 0o700)
    cipher = EmergencyCipher.open(key_path, 1, create_if_missing=True)
    operation_lock = threading.Lock()
    sink = SqlAlchemyTombstoneSink(postgres_dsn)
    job_state = SqlAlchemyJobStateProvider(postgres_dsn)
    reapplier = TombstoneReapplier(sink)
    service = BackupService(
        store,
        cipher,
        root,
        chat_keys_ref=cast(Path, chat_keys_ref),
        emergency_keys_ref=cast(Path, emergency_keys_ref),
        postgres_export=SqlAlchemyPostgresExporter(postgres_dsn),
        config_export=DictConfigExportProvider({"secret_generation": 0}),
        asset_manifest=StaticAssetManifestProvider(()),
        auth_manifest=auth_manifest_provider or _UnavailableAuthManifestProvider(),
        job_state=job_state,
        policy=policy,
        tombstone_sink=sink,
        operation_lock=operation_lock,
    )
    verifier = RestoreVerifier(
        store,
        cipher,
        root,
        auth_restore_runner=auth_restore_runner or _UnavailableAuthRestoreRunner(),
        tombstone_sink=sink,
        job_state=job_state,
        index_verifier=SqlAlchemyIndexVerifier(postgres_dsn),
        redis_rebuilder=redis_rebuilder or _FailClosedRedisRebuilder(),
        target=replay_target,
        boundary_verifier=boundary_verifier or CharacterBoundaryVerifier(store=store),
        cipher_provider=lambda: service.backup_cipher,
        policy=policy,
        chat_keys_ref=chat_keys_ref,
        emergency_keys_ref=emergency_keys_ref,
        operation_lock=operation_lock,
    )
    return BackupRuntime(
        service=service,
        verifier=verifier,
        policy_view=service.policy.to_view(),
        reapplier=reapplier,
    )


class BackupScopeView(BaseModel):
    """Snapshot and regular backup scopes with Redis exclusion."""

    model_config = ConfigDict(extra="forbid")

    snapshot_scope: list[str]
    regular_backup_scope: list[str]
    redis_backed_up: bool


class RestoreLimitsView(BaseModel):
    """Bounded restore limits without paths or key references."""

    model_config = ConfigDict(extra="forbid")

    max_artifact_bytes: int
    owner_authenticated: bool
    restore_guard_fail_closed: bool


class PostRetentionPolicyView(BaseModel):
    """Post-retention deletion policy without provider secrets."""

    model_config = ConfigDict(extra="forbid")

    tombstone_reapply: bool
    backup_retention_days: int
    backup_retention_count: int
    offsite_enabled: bool
    external_provider_copies_removed: bool


class BackupFailureView(BaseModel):
    """One recorded backup or restore failure."""

    model_config = ConfigDict(extra="forbid")

    operation: str
    reason: str
    at: str | None = None


class BackupConflictView(BaseModel):
    """One recorded backup or restore conflict."""

    model_config = ConfigDict(extra="forbid")

    operation: str
    reason: str
    at: str | None = None
    count: int = 1


class BackupLastView(BaseModel):
    """Summary of the most recent regular backup."""

    model_config = ConfigDict(extra="forbid")

    backup_id: str | None
    at: str | None
    kind: str | None
    offsite_status: str | None
    artifact_count: int
    tombstone_count: int


class RestoreLastView(BaseModel):
    """Summary of the most recent restore verification."""

    model_config = ConfigDict(extra="forbid")

    backup_id: str | None
    at: str | None
    transition_ready: bool | None
    measured_rpo_seconds: float | None
    measured_rto_seconds: float | None
    loss_window_seconds: float | None
    snapshot_recovery_point_at: str | None
    regular_backup_recovery_point_at: str | None
    failure_reason: str | None


class BackupStatusView(BaseModel):
    """Public backup status without paths, keys, secrets or user text."""

    model_config = ConfigDict(extra="forbid")

    configured: bool
    reason: str | None = None
    scope: BackupScopeView
    rpo_target_seconds: int
    rto_target_seconds: int
    restore_limits: RestoreLimitsView
    post_retention_policy: PostRetentionPolicyView
    snapshot_recovery_point_at: str | None = None
    regular_backup_recovery_point_at: str | None = None
    measured_rpo_seconds: float | None = None
    measured_rto_seconds: float | None = None
    loss_window_seconds: float | None = None
    last_backup: BackupLastView | None = None
    last_restore: RestoreLastView | None = None
    failures: list[BackupFailureView] = Field(default_factory=list)
    conflicts: list[BackupConflictView] = Field(default_factory=list)


class BackupResultView(BaseModel):
    """Scalar result of one regular backup creation."""

    model_config = ConfigDict(extra="forbid")

    backup_id: str
    status: str
    created_at: str
    artifact_count: int
    tombstone_count: int
    pruned_count: int
    offsite_status: Literal["disabled", "uploaded", "failed"]
    duration_seconds: float
    failure_reason: str | None = None


class RestoreChecksView(BaseModel):
    """Restore verification checks without entity identifiers or paths."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    manifest_checksum: str = "pending"
    artifact_checksums: str = "pending"
    schema_check: str = Field(default="pending", alias="schema")
    auth_identity: str = "pending"
    revocations: str = "pending"
    key_custody: str = "pending"
    secret_rotation: str = "pending"
    indexes: str = "pending"
    job_state: str = "pending"
    tombstones: str = "pending"
    duplicate_effects: str = "pending"
    redis_rebuild: str = "pending"
    boundary: str = "pending"


class RestoreReportView(BaseModel):
    """Restore verification report with scalar counts and check statuses."""

    model_config = ConfigDict(extra="forbid")

    backup_id: str
    status: str
    transition_ready: bool
    checks: RestoreChecksView
    tombstones_reapplied: int = 0
    resurrection_blocked: int = 0
    duplicate_effects_blocked: int = 0
    unknown_effects: int = 0
    conflicts: int = 0
    measured_rpo_seconds: float = 0.0
    measured_rto_seconds: float = 0.0
    loss_window_seconds: float = 0.0
    snapshot_recovery_point_at: str | None = None
    regular_backup_recovery_point_at: str | None = None
    failure_reason: str | None = None


class RestoreRequest(BaseModel):
    """Restore target restricted to an existing backup identifier."""

    model_config = ConfigDict(extra="forbid")

    backup_id: str = Field(pattern=r"^[a-z0-9-]{8,64}$")


def _runtime(app: FastAPI) -> BackupRuntime | None:
    runtime = getattr(app.state, "backup_runtime", None)
    return runtime if isinstance(runtime, BackupRuntime) else None


def _emergency_blocks_restore(app: FastAPI) -> bool:
    coordinator = getattr(app.state, "emergency_coordinator", None)
    if coordinator is None:
        return False
    mode = getattr(coordinator, "mode", None)
    return isinstance(mode, str) and mode in _EMERGENCY_BLOCKING_MODES


def _safe_reason(exc: BaseException, default: str) -> str:
    message = str(exc)
    if isinstance(exc, EmergencyError) and _SAFE_REASON_PATTERN.fullmatch(message):
        return message
    return default


def _restore_failure_reason(exc: BaseException) -> str:
    if isinstance(exc, SchemaMismatchError):
        return "schema_mismatch"
    return _safe_reason(exc, "restore_failed")


def _error_response(status_code: int, error: str, reason: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": error, "reason": reason},
        headers={"Cache-Control": "no-store"},
    )


def _scope_view(policy: BackupPolicyView) -> BackupScopeView:
    return BackupScopeView(
        snapshot_scope=list(policy.snapshot_scope),
        regular_backup_scope=list(policy.regular_backup_scope),
        redis_backed_up=bool(policy.redis_backed_up),
    )


def _restore_limits_view(policy: BackupPolicyView) -> RestoreLimitsView:
    limits = policy.restore_limits
    return RestoreLimitsView(
        max_artifact_bytes=int(limits.max_artifact_bytes),
        owner_authenticated=bool(limits.owner_authenticated),
        restore_guard_fail_closed=bool(limits.restore_guard_fail_closed),
    )


def _post_retention_view(policy: BackupPolicyView) -> PostRetentionPolicyView:
    retention = policy.post_retention_policy
    return PostRetentionPolicyView(
        tombstone_reapply=bool(retention.tombstone_reapply),
        backup_retention_days=int(retention.backup_retention_days),
        backup_retention_count=int(retention.backup_retention_count),
        offsite_enabled=bool(retention.offsite_enabled),
        external_provider_copies_removed=bool(
            retention.external_provider_copies_removed
        ),
    )


def _last_backup_view(status: BackupStatus) -> BackupLastView | None:
    if status.last_backup_id is None:
        return None
    return BackupLastView(
        backup_id=status.last_backup_id,
        at=status.last_backup_at,
        kind=status.last_backup_kind,
        offsite_status=status.last_backup_offsite_status,
        artifact_count=int(status.last_backup_artifact_count),
        tombstone_count=int(status.last_backup_tombstone_count),
    )


def _last_restore_view(status: BackupStatus) -> RestoreLastView | None:
    if status.last_restore_backup_id is None and status.last_restore_at is None:
        return None
    return RestoreLastView(
        backup_id=status.last_restore_backup_id,
        at=status.last_restore_at,
        transition_ready=status.last_restore_transition_ready,
        measured_rpo_seconds=status.last_restore_measured_rpo_seconds,
        measured_rto_seconds=status.last_restore_measured_rto_seconds,
        loss_window_seconds=status.last_restore_loss_window_seconds,
        snapshot_recovery_point_at=status.last_restore_snapshot_recovery_point_at,
        regular_backup_recovery_point_at=(
            status.last_restore_regular_backup_recovery_point_at
        ),
        failure_reason=status.last_restore_failure_reason,
    )


def _configured_status_view(
    status: BackupStatus, policy: BackupPolicyView
) -> BackupStatusView:
    return BackupStatusView(
        configured=True,
        reason=None,
        scope=_scope_view(policy),
        rpo_target_seconds=int(policy.rpo_target_seconds),
        rto_target_seconds=int(policy.rto_target_seconds),
        restore_limits=_restore_limits_view(policy),
        post_retention_policy=_post_retention_view(policy),
        snapshot_recovery_point_at=status.last_restore_snapshot_recovery_point_at,
        regular_backup_recovery_point_at=(
            status.last_restore_regular_backup_recovery_point_at
        ),
        measured_rpo_seconds=status.last_restore_measured_rpo_seconds,
        measured_rto_seconds=status.last_restore_measured_rto_seconds,
        loss_window_seconds=status.last_restore_loss_window_seconds,
        last_backup=_last_backup_view(status),
        last_restore=_last_restore_view(status),
        failures=[
            BackupFailureView(operation=item.operation, reason=item.reason, at=item.at)
            for item in status.failures
        ],
        conflicts=[
            BackupConflictView(
                operation=item.operation,
                reason=item.reason,
                at=item.at,
                count=int(item.count),
            )
            for item in status.conflicts
        ],
    )


def _status_view(runtime: BackupRuntime | None) -> BackupStatusView:
    if runtime is None:
        policy = BackupPolicy().to_view()
        return BackupStatusView(
            configured=False,
            reason="unconfigured",
            scope=_scope_view(policy),
            rpo_target_seconds=int(policy.rpo_target_seconds),
            rto_target_seconds=int(policy.rto_target_seconds),
            restore_limits=_restore_limits_view(policy),
            post_retention_policy=_post_retention_view(policy),
        )
    return _configured_status_view(runtime.service.status(), runtime.policy_view)


def _check_value(checks: object, *names: str) -> str:
    mapping = checks if isinstance(checks, Mapping) else None
    for name in names:
        value: object
        if mapping is not None:
            value = mapping.get(name)
        else:
            value = getattr(checks, name, None)
        if isinstance(value, str) and value:
            return value
    return "pending"


def _checks_view(report: RestoreReport) -> RestoreChecksView:
    checks: object = report.checks
    schema_status = _check_value(checks, "schema")
    if _check_value(checks, "emergency_store") == "failed":
        schema_status = "failed"
    return RestoreChecksView(
        manifest_checksum=_check_value(checks, "manifest_checksum", "manifest"),
        artifact_checksums=_check_value(checks, "artifact_checksums", "artifacts"),
        schema_check=schema_status,
        auth_identity=_check_value(checks, "auth_identity", "auth"),
        revocations=_check_value(checks, "revocations", "auth"),
        key_custody=_check_value(checks, "key_custody", "config"),
        secret_rotation=_check_value(checks, "secret_rotation", "config"),
        indexes=_check_value(checks, "indexes"),
        job_state=_check_value(checks, "job_state", "jobs"),
        tombstones=_check_value(checks, "tombstones"),
        duplicate_effects=_check_value(checks, "duplicate_effects", "effects"),
        redis_rebuild=_check_value(checks, "redis_rebuild", "redis"),
        boundary=_check_value(checks, "boundary"),
    )


def _report_view(report: RestoreReport) -> RestoreReportView:
    tombstone_report = report.tombstone_report
    return RestoreReportView(
        backup_id=report.backup_id,
        status=report.status,
        transition_ready=bool(report.transition_ready),
        checks=_checks_view(report),
        tombstones_reapplied=int(tombstone_report.applied),
        resurrection_blocked=int(tombstone_report.resurrection_blocked),
        duplicate_effects_blocked=int(report.blocked_completed_effects),
        unknown_effects=len(report.unknown_effects),
        conflicts=len(report.conflicts),
        measured_rpo_seconds=float(report.measured_rpo_seconds),
        measured_rto_seconds=float(report.measured_rto_seconds),
        loss_window_seconds=float(report.loss_window_seconds),
        snapshot_recovery_point_at=report.snapshot_recovery_point_at,
        regular_backup_recovery_point_at=report.regular_backup_recovery_point_at,
        failure_reason=report.failure_reason,
    )


def _blocked_report_view(
    backup_id: str, reason: str, duration_seconds: float
) -> RestoreReportView:
    checks = RestoreChecksView()
    lowered = reason.lower()
    if lowered.startswith("manifest") or lowered in {
        "invalid_backup_id",
        "backup_not_found",
    }:
        checks = checks.model_copy(update={"manifest_checksum": "failed"})
    elif "schema" in lowered:
        checks = checks.model_copy(update={"schema_check": "failed"})
    elif any(marker in lowered for marker in _ARTIFACT_FAILURE_MARKERS):
        checks = checks.model_copy(update={"artifact_checksums": "failed"})
    return RestoreReportView(
        backup_id=backup_id,
        status="blocked",
        transition_ready=False,
        checks=checks,
        measured_rto_seconds=duration_seconds,
        failure_reason=reason,
    )


def _result_view(result: BackupResult, duration_seconds: float) -> BackupResultView:
    return BackupResultView(
        backup_id=result.backup_id,
        status="completed",
        created_at=result.created_at,
        artifact_count=int(result.artifact_count),
        tombstone_count=int(result.manifest.tombstone_count),
        pruned_count=len(result.pruned_backup_ids),
        offsite_status=result.offsite_status,
        duration_seconds=duration_seconds,
        failure_reason=None,
    )


def install_backup(app: FastAPI, owner: Authorize) -> None:
    """Install backup status, backup creation and restore routes."""

    Owner = Annotated[UUID, Depends(owner)]

    @app.get("/api/v1/ops/backup/status", response_model=BackupStatusView)
    async def ops_backup_status(
        request: Request,
        response: Response,
        owner_id: Owner,
    ) -> BackupStatusView:
        del owner_id
        response.headers["Cache-Control"] = "no-store"
        runtime = _runtime(request.app)
        if runtime is None:
            return _status_view(None)
        return await asyncio.to_thread(_status_view, runtime)

    @app.post("/api/v1/ops/backup", response_model=BackupResultView)
    async def ops_backup_create(
        request: Request,
        response: Response,
        owner_id: Owner,
    ) -> BackupResultView | JSONResponse:
        runtime = _runtime(request.app)
        if runtime is None:
            return _error_response(503, "backup_unavailable", "unconfigured")
        started = time.monotonic()
        try:
            result = await asyncio.to_thread(runtime.service.create_backup, owner_id)
        except BackupConflictError as exc:
            return _error_response(
                409, "backup_conflict", _safe_reason(exc, "backup_conflict")
            )
        except EmergencyError as exc:
            return _error_response(
                503, "backup_failed", _safe_reason(exc, "backup_failed")
            )
        duration = max(0.0, time.monotonic() - started)
        response.headers["Cache-Control"] = "no-store"
        return _result_view(result, duration)

    @app.post("/api/v1/ops/restore", response_model=RestoreReportView)
    async def ops_restore(
        request: Request,
        response: Response,
        body: RestoreRequest,
        owner_id: Owner,
    ) -> RestoreReportView | JSONResponse:
        runtime = _runtime(request.app)
        if runtime is None:
            return _error_response(503, "backup_unavailable", "unconfigured")
        if _emergency_blocks_restore(request.app):
            return _error_response(503, "emergency_active", "emergency_mode_active")
        started = time.monotonic()
        trace_id: object = getattr(request.state, "trace_id", None)
        if not isinstance(trace_id, UUID):
            trace_id = uuid4()
        try:
            report = await asyncio.to_thread(
                runtime.verifier.verify_and_restore,
                body.backup_id,
                owner_id=owner_id,
                trace_id=trace_id,
            )
        except EmergencyError as exc:
            duration = max(0.0, time.monotonic() - started)
            response.headers["Cache-Control"] = "no-store"
            return _blocked_report_view(
                body.backup_id, _restore_failure_reason(exc), duration
            )
        response.headers["Cache-Control"] = "no-store"
        return _report_view(report)
