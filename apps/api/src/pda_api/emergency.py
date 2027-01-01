"""Emergency mode status API (Issue #37).

Exposes only bounded status fields from the local emergency coordinator. Paths,
encryption keys, secrets and user content are never part of this view.
"""

import os
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from pda_persistence.emergency import (
    DEFAULT_MIN_FREE_BYTES,
    EmergencyCipher,
    EmergencyCoordinator,
    EmergencyJournal,
    EmergencyStore,
    JournalReplayer,
    ReplayTarget,
    SnapshotProjector,
)

type Authorize = Callable[[Request], Awaitable[UUID]]
type BannerState = Literal["emergency", "read_only"]
type EmergencyModeView = Literal[
    "normal", "emergency", "read_only", "recovering", "blocked"
]

_MUTATING_METHODS: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_WRITE_GATE_EXEMPT_PREFIXES: tuple[str, ...] = (
    "/health/",
    "/api/v1/ops/",
    "/api/v1/auth/",
)


@dataclass(frozen=True, slots=True)
class EmergencyRuntime:
    """Runtime objects that make the local emergency subsystem active."""

    store: EmergencyStore
    projector: SnapshotProjector
    journal: EmergencyJournal
    coordinator: EmergencyCoordinator
    replayer: JournalReplayer | None = None


class ReplaySummaryView(BaseModel):
    """Scalar-only replay summary without entity IDs, payloads or paths."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["completed", "degraded", "failed"]
    frozen_sequence: int = 0
    applied_count: int = 0
    skipped_duplicate_count: int = 0
    tombstone_first_count: int = 0
    conflict_count: int = 0
    unknown_effect_count: int = 0
    checksum_verified: bool = False
    measured_rpo_seconds: float | None = None
    measured_rto_seconds: float | None = None
    loss_window_seconds: float | None = None


class EmergencyView(BaseModel):
    """Public emergency status without paths, keys, secrets or user text."""

    model_config = ConfigDict(extra="forbid")

    mode: EmergencyModeView = "normal"
    banner: BannerState | None = None
    writable: bool = False
    owner_epoch: int = 0
    snapshot_version: int = 0
    snapshot_at: datetime | None = None
    journal_sequence: int = 0
    journal_available: bool = False
    auth_fresh: bool = False
    policy_fresh: bool = False
    settings_fresh: bool = False
    secrets_fresh: bool = False
    reason: str | None = None
    replay: ReplaySummaryView | None = None


def build_emergency_runtime(
    db_path: Path,
    key_path: Path,
    *,
    chat_keys_ref: Path | None = None,
    writer_id: str | None = None,
    failure_threshold: int = 3,
    min_free_bytes: int = DEFAULT_MIN_FREE_BYTES,
    replay_target: ReplayTarget | None = None,
) -> EmergencyRuntime:
    """Build the local emergency store, projector, journal and coordinator.

    The emergency key ring must remain separate from the chat key ring so a
    compromise or rotation of one cannot silently unlock the other.
    """
    db_file = Path(db_path)
    key_file = Path(key_path)
    if (
        chat_keys_ref is not None
        and key_file.resolve() == Path(chat_keys_ref).resolve()
    ):
        raise ValueError("emergency key ring must be separate from the chat key ring")
    for directory in {db_file.parent, key_file.parent}:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name != "nt":
            with suppress(OSError):
                os.chmod(directory, 0o700)
    cipher = EmergencyCipher.open(
        key_file,
        1,
        create_if_missing=True,
        database_exists=db_file.exists(),
    )
    store = EmergencyStore(
        db_file,
        cipher,
        writer_id=writer_id,
        min_free_bytes=min_free_bytes,
    )
    replayer: JournalReplayer | None = None
    try:
        projector = SnapshotProjector(store, cipher)
        journal = EmergencyJournal(store, cipher)
        coordinator = EmergencyCoordinator(
            failure_threshold=failure_threshold,
            store=store,
            writer_id=writer_id,
        )
        if replay_target is not None:
            replayer = JournalReplayer(
                store=store,
                journal=journal,
                projector=projector,
                coordinator=coordinator,
                target=replay_target,
            )
        coordinator.resume_persisted_recovery()
    except BaseException:
        store.close()
        raise
    return EmergencyRuntime(
        store=store,
        projector=projector,
        journal=journal,
        coordinator=coordinator,
        replayer=replayer,
    )


def _coordinator(app: FastAPI) -> Any:
    return getattr(app.state, "emergency_coordinator", None)


def emergency_banner_from_app(app: FastAPI) -> BannerState | None:
    coordinator = _coordinator(app)
    if coordinator is None:
        return None
    banner = coordinator.status().banner
    if banner == "emergency" or banner == "read_only":
        return banner
    return None


def journal_available_from_app(app: FastAPI) -> bool:
    coordinator = _coordinator(app)
    if coordinator is None:
        return False
    return bool(coordinator.status().journal_available)


def _scalar_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _scalar_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _replay_status(value: object) -> Literal["completed", "degraded", "failed"] | None:
    if value == "completed":
        return "completed"
    if value == "degraded":
        return "degraded"
    if value == "failed":
        return "failed"
    return None


def _replay_count(report: object, items_attr: str, count_attr: str) -> int:
    items = getattr(report, items_attr, None)
    if isinstance(items, (tuple, list)):
        return len(items)
    return _scalar_int(getattr(report, count_attr, 0))


def _replay_summary(report: object | None) -> ReplaySummaryView | None:
    if report is None:
        return None
    status = _replay_status(getattr(report, "status", None))
    if status is None:
        return None
    return ReplaySummaryView(
        status=status,
        frozen_sequence=_scalar_int(getattr(report, "frozen_sequence", 0)),
        applied_count=_scalar_int(getattr(report, "applied_count", 0)),
        skipped_duplicate_count=_scalar_int(
            getattr(report, "skipped_duplicate_count", 0)
        ),
        tombstone_first_count=_scalar_int(getattr(report, "tombstone_first_count", 0)),
        conflict_count=_replay_count(report, "conflicts", "conflict_count"),
        unknown_effect_count=_replay_count(
            report, "unknown_effects", "unknown_effect_count"
        ),
        checksum_verified=bool(getattr(report, "checksum_verified", False)),
        measured_rpo_seconds=_scalar_float(
            getattr(report, "measured_rpo_seconds", None)
        ),
        measured_rto_seconds=_scalar_float(
            getattr(report, "measured_rto_seconds", None)
        ),
        loss_window_seconds=_scalar_float(getattr(report, "loss_window_seconds", None)),
    )


def emergency_view_from_app(app: FastAPI) -> EmergencyView:
    coordinator = _coordinator(app)
    if coordinator is None:
        return EmergencyView(
            mode="normal",
            banner=None,
            writable=False,
            owner_epoch=0,
            snapshot_version=0,
            snapshot_at=None,
            journal_sequence=0,
            journal_available=False,
            auth_fresh=False,
            policy_fresh=False,
            settings_fresh=False,
            secrets_fresh=False,
            reason="unconfigured",
        )
    status = coordinator.status()
    report = getattr(app.state, "emergency_replay_report", None) or getattr(
        coordinator, "replay_report", None
    )
    return EmergencyView(
        mode=status.mode,
        banner=status.banner,
        writable=bool(status.writable),
        owner_epoch=int(status.owner_epoch),
        snapshot_version=int(status.snapshot_version),
        snapshot_at=status.snapshot_at,
        journal_sequence=int(status.journal_sequence),
        journal_available=bool(status.journal_available),
        auth_fresh=bool(status.auth_fresh),
        policy_fresh=bool(status.policy_fresh),
        settings_fresh=bool(status.settings_fresh),
        secrets_fresh=bool(status.secrets_fresh),
        reason=status.reason,
        replay=_replay_summary(report),
    )


def _write_gate_blocks(request: Request) -> bool:
    coordinator = _coordinator(request.app)
    if coordinator is None:
        return False
    if coordinator.normal_write_gate.is_open:
        return False
    if request.method not in _MUTATING_METHODS:
        return False
    return not request.url.path.startswith(_WRITE_GATE_EXEMPT_PREFIXES)


def install_emergency(app: FastAPI, owner: Authorize) -> None:
    """Install emergency status and normal-write gate middleware."""

    @app.middleware("http")
    async def emergency_write_gate(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if _write_gate_blocks(request):
            return JSONResponse(
                status_code=503,
                content={"error": "emergency_read_only"},
                headers={"Cache-Control": "no-store"},
            )
        return await call_next(request)

    Owner = Annotated[UUID, Depends(owner)]

    @app.get("/api/v1/ops/emergency", response_model=EmergencyView)
    async def ops_emergency(
        request: Request,
        response: Response,
        owner_id: Owner,
    ) -> EmergencyView:
        del owner_id
        response.headers["Cache-Control"] = "no-store"
        return emergency_view_from_app(request.app)
