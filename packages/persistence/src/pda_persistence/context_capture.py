"""Encrypted debug context capture storage (ADR-032 / FR-13)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import AsyncGenerator, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.keywrap import InvalidUnwrap
from pydantic import BaseModel, ConfigDict, JsonValue
from sqlalchemy import (
    and_,
    delete,
    false,
    func,
    literal,
    or_,
    select,
    true,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from pda_logging import LogLevel, get_logger
from pda_logging.redaction import classify_exception
from pda_logging.timing import MonotonicTimer
from pda_persistence.capture_limits import (
    DEFAULT_CAPTURE_STEP_MAX_BYTES,
    DEFAULT_CAPTURE_TOTAL_MAX_BYTES,
    MIN_CAPTURE_MAX_BYTES,
    prepare_capture_payload,
)
from pda_persistence.db import session_scope
from pda_persistence.schema import (
    auth_audit,
    context_capture,
    deletion_tombstone,
    settings,
)
from pda_persistence.settings import ChatCipher
from pda_providers.capture import (
    CaptureKind,
    CaptureLocation,
    CaptureMissingReason,
    CaptureOutcome,
    CaptureStatus,
    CaptureStepRecord,
    CaptureStreamKind,
    CaptureTruncationReason,
    ContextCaptureUnavailable,
)

_BINDING_PREFIX = b"context-capture:"
RETENTION_BATCH_SIZE = 1000
_RETENTION_LOGGER = get_logger("retention")


def _emit_retention_cleanup(
    *,
    stage: str,
    event: str,
    outcome: str,
    reason: str,
    duration_ms: int,
    processed_count: int,
    deleted_count: int,
    deletion_scope: dict[str, int],
) -> None:
    """Emit one safe structured TTL/retention cleanup event (LOG-33).

    Only aggregate counts, allow-listed stage/outcome/reason codes and a
    monotonic duration are recorded. Deleted content, paths and record or
    conversation identifiers are never included; trace context is suppressed
    so no tracking identifiers are attached. Cleanup is local-store only:
    events never claim external provider or immediate all-backup deletion and
    ``external_deletion_guaranteed`` is always ``False``.
    """

    safe_duration = max(0, int(duration_ms))
    fields: dict[str, object] = {
        "stage": stage,
        "processed_count": max(0, int(processed_count)),
        "deleted_count": max(0, int(deleted_count)),
        "deletion_scope": {
            key: max(0, int(value)) for key, value in deletion_scope.items()
        },
        "outcome": outcome,
        "reason": reason,
        "duration_ms": safe_duration,
        "external_deletion_guaranteed": False,
    }
    if outcome == "ok":
        level = LogLevel.INFO
    elif outcome == "partial":
        level = LogLevel.WARNING
    else:
        level = LogLevel.ERROR
    try:
        _RETENTION_LOGGER.emit(
            event,
            level=level,
            message=(
                "retention cleanup finished"
                if event == "retention.cleanup.finished"
                else "retention cleanup failed"
            ),
            outcome=outcome,
            reason=reason,
            duration_ms=safe_duration,
            fields=fields,
            trace={},
        )
    except Exception:  # noqa: BLE001 - diagnostics must never break cleanup
        return


def _canonical_body_text(body: object) -> str:
    if isinstance(body, str):
        return body
    return json.dumps(body, ensure_ascii=False, separators=(",", ":"))


def _redacted_body(body: JsonValue | None) -> JsonValue | None:
    if body is None:
        return None
    text = _canonical_body_text(body)
    return {
        "length": len(text),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }


def _export_target_id(
    kind: CaptureStreamKind, stream_id: UUID, *, redacted: bool
) -> str:
    mode = "redacted" if redacted else "raw"
    return f"context_capture:{kind}:{stream_id}:{mode}"


class ContextCaptureMissing(Exception):
    """The requested stream or step does not exist for the owner."""


class ContextCaptureConflict(RuntimeError):
    """The capture settings version conflicts with stored state."""


class ContextCaptureInvalid(ValueError):
    """The supplied capture settings value is invalid."""


@dataclass(frozen=True)
class CaptureRetentionConfig:
    default_days: int = 7
    min_days: int = 1
    max_days: int = 30

    def __post_init__(self) -> None:
        for name in ("default_days", "min_days", "max_days"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(  # noqa: TRY004 - contract requires ValueError
                    f"capture retention {name} must be an integer"
                )
        if self.min_days < 1:
            raise ValueError("capture retention min_days must be at least 1")
        if not self.min_days <= self.default_days <= self.max_days:
            raise ValueError(
                "capture retention bounds must satisfy "
                "min_days <= default_days <= max_days"
            )


def _resolve_trace_id(trace_id: UUID | str | None) -> UUID:
    if isinstance(trace_id, UUID):
        return trace_id
    if isinstance(trace_id, str):
        try:
            return UUID(trace_id)
        except ValueError:
            return uuid4()
    return uuid4()


class CaptureCharacterView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    name: str | None = None
    bundle_version: int | None = None


class CaptureStreamSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: CaptureStreamKind
    stream_id: UUID
    character: CaptureCharacterView | None = None
    step_count: int
    first_captured_at: datetime
    last_captured_at: datetime


class CaptureStreamPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[CaptureStreamSummary]
    next_cursor: int | None = None


class CaptureComponentView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    location: CaptureLocation
    kind: CaptureKind
    chars: int
    tokens: int
    token_measured: bool
    token_offset: int
    ref: dict[str, JsonValue] | None = None
    body: JsonValue | None = None
    truncated: bool = False


class CaptureUsageView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input_tokens: int
    output_tokens: int
    total_tokens: int
    measured: bool
    pricing_version: int | None = None


class CaptureSettingsView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    core_prompt_version: int
    prompt_hash: str
    character_id: UUID | None = None
    character_name: str | None = None
    bundle_version: int | None = None
    model: str
    provider_id: UUID | None = None
    provider_key: str | None = None


class CaptureStepView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    request_id: UUID
    trace_id: UUID
    turn_id: UUID
    stream_kind: CaptureStreamKind
    stream_id: UUID
    started_at: datetime
    ended_at: datetime
    outcome: CaptureOutcome
    error_code: str | None = None
    capture_status: CaptureStatus = "captured"
    missing_reason: CaptureMissingReason | None = None
    truncated: bool = False
    truncation_reason: CaptureTruncationReason | None = None
    stored_bytes: int = 0
    model: str
    provider_id: UUID | None = None
    provider_key: str | None = None
    usage: CaptureUsageView
    settings: CaptureSettingsView
    components: list[CaptureComponentView]


class CaptureStepsView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stream: CaptureStreamSummary
    steps: list[CaptureStepView]


class CaptureExportView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format_version: Literal[1] = 1
    exported_at: datetime
    redacted: bool = False
    stream: CaptureStreamSummary
    steps: list[CaptureStepView]


class CaptureConfigView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool
    retention_days: int
    default_retention_days: int
    min_retention_days: int
    max_retention_days: int
    version: int
    updated_at: datetime | None = None


class CaptureStorageSummaryView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capture_count: int
    total_bytes: int
    oldest_captured_at: datetime | None = None


class CaptureDeleteResultView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deleted_count: int


async def _write_capture_tombstones(
    session: AsyncSession,
    rows: Iterable[Mapping[str, object]],
    deleted_at: datetime,
) -> None:
    row_list = list(rows)
    for start in range(0, len(row_list), RETENTION_BATCH_SIZE):
        chunk = row_list[start : start + RETENTION_BATCH_SIZE]
        statement = pg_insert(deletion_tombstone).values(
            [
                {
                    "entity_type": "context_capture",
                    "entity_id": row["id"],
                    "deleted_at": deleted_at,
                    "scope_kind": (
                        "character"
                        if row["character_id"] is not None
                        else "owner_shared"
                    ),
                    "version": 1,
                    "propagation_state": "propagated",
                }
                for row in chunk
            ]
        )
        statement = statement.on_conflict_do_update(
            index_elements=["entity_type", "entity_id"],
            set_={
                "deleted_at": statement.excluded.deleted_at,
                "scope_kind": statement.excluded.scope_kind,
                "version": statement.excluded.version,
                "propagation_state": "propagated",
            },
        )
        await session.execute(statement)


async def _soft_delete_captures(
    session: AsyncSession,
    *,
    owner_id: UUID,
    match: ColumnElement[bool],
    now: datetime,
) -> int:
    deleted = (
        (
            await session.execute(
                update(context_capture)
                .where(
                    context_capture.c.owner_id == owner_id,
                    context_capture.c.deleted_at.is_(None),
                    match,
                )
                .values(
                    deleted_at=now,
                    components_cipher=b"",
                    recalled_memory_ids=[],
                )
                .returning(context_capture.c.id, context_capture.c.character_id)
            )
        )
        .mappings()
        .all()
    )
    if not deleted:
        return 0
    await _write_capture_tombstones(session, deleted, now)
    return len(deleted)


async def soft_delete_captures_for_conversation(
    session: AsyncSession,
    *,
    owner_id: UUID,
    conversation_id: UUID,
    now: datetime,
) -> int:
    return await _soft_delete_captures(
        session,
        owner_id=owner_id,
        match=and_(
            context_capture.c.stream_kind == "conversation",
            context_capture.c.stream_id == conversation_id,
        ),
        now=now,
    )


async def soft_delete_captures_for_turns(
    session: AsyncSession,
    *,
    owner_id: UUID,
    turn_ids: Iterable[UUID],
    now: datetime,
) -> int:
    ids = list(dict.fromkeys(turn_ids))
    if not ids:
        return 0
    deleted = 0
    for start in range(0, len(ids), RETENTION_BATCH_SIZE):
        chunk = ids[start : start + RETENTION_BATCH_SIZE]
        deleted += await _soft_delete_captures(
            session,
            owner_id=owner_id,
            match=and_(
                context_capture.c.stream_kind == "conversation",
                context_capture.c.turn_id.in_(chunk),
            ),
            now=now,
        )
    return deleted


async def soft_delete_captures_for_memory(
    session: AsyncSession,
    *,
    owner_id: UUID,
    memory_id: UUID,
    scope_kind: str,
    character_id: UUID | None,
    now: datetime,
) -> int:
    if scope_kind == "owner_shared":
        scope_match: ColumnElement[bool] = true()
    elif scope_kind == "character":
        scope_match = (
            context_capture.c.character_id == character_id
            if character_id is not None
            else false()
        )
    else:
        raise ValueError(f"unsupported scope_kind: {scope_kind}")
    match = or_(
        context_capture.c.recalled_memory_ids.contains(
            literal(
                [memory_id],
                type_=context_capture.c.recalled_memory_ids.type,
            )
        ),
        and_(
            func.cardinality(context_capture.c.recalled_memory_ids) == 0,
            scope_match,
        ),
    )
    return await _soft_delete_captures(
        session,
        owner_id=owner_id,
        match=match,
        now=now,
    )


class PostgresContextCapture:
    """Owner-scoped encrypted context capture repository."""

    SETTINGS_SCOPE = "diagnostics"
    SETTINGS_KEY = "context_capture"

    def __init__(
        self,
        session_factory,
        cipher: ChatCipher,
        config: CaptureRetentionConfig | None = None,
        *,
        step_max_bytes: int = DEFAULT_CAPTURE_STEP_MAX_BYTES,
        total_max_bytes: int = DEFAULT_CAPTURE_TOTAL_MAX_BYTES,
    ) -> None:
        if not (MIN_CAPTURE_MAX_BYTES <= step_max_bytes <= total_max_bytes):
            raise ValueError(
                "step_max_bytes must be at least "
                f"{MIN_CAPTURE_MAX_BYTES} and not exceed total_max_bytes"
            )
        self._sessions = session_factory
        self._cipher = cipher
        self._config = config or CaptureRetentionConfig()
        self._step_max_bytes = step_max_bytes
        self._total_max_bytes = total_max_bytes

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with session_scope(self._sessions) as session:
                yield session
        except ContextCaptureUnavailable:
            raise
        except ContextCaptureInvalid:
            raise
        except KeyError, InvalidUnwrap:
            raise ContextCaptureUnavailable("encryption_unavailable") from None
        except InvalidTag, ValueError:
            raise ContextCaptureUnavailable("corrupt_payload") from None
        except SQLAlchemyError, OSError, TimeoutError:
            raise ContextCaptureUnavailable("database_unavailable") from None

    @staticmethod
    def _binding(step_id: UUID) -> bytes:
        return _BINDING_PREFIX + step_id.bytes

    async def enabled(self, owner_id: UUID) -> bool:
        """Capture is enabled by default; a stored owner setting can turn it off."""
        return (await self.get_settings(owner_id)).enabled

    async def get_settings(self, owner_id: UUID) -> CaptureConfigView:
        del owner_id  # single-owner product; settings scope is global
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(
                            settings.c.value,
                            settings.c.version,
                            settings.c.updated_at,
                        ).where(
                            settings.c.scope == self.SETTINGS_SCOPE,
                            settings.c.key == self.SETTINGS_KEY,
                        )
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return CaptureConfigView(
                enabled=True,
                retention_days=self._config.default_days,
                default_retention_days=self._config.default_days,
                min_retention_days=self._config.min_days,
                max_retention_days=self._config.max_days,
                version=0,
                updated_at=None,
            )
        raw = row["value"]
        payload = json.loads(raw) if isinstance(raw, str) else raw
        enabled = True
        retention_days = self._config.default_days
        if isinstance(payload, dict):
            value = payload.get("enabled")
            if isinstance(value, bool):
                enabled = value
            stored_days = payload.get("retention_days")
            if (
                isinstance(stored_days, int)
                and not isinstance(stored_days, bool)
                and self._config.min_days <= stored_days <= self._config.max_days
            ):
                retention_days = stored_days
        return CaptureConfigView(
            enabled=enabled,
            retention_days=retention_days,
            default_retention_days=self._config.default_days,
            min_retention_days=self._config.min_days,
            max_retention_days=self._config.max_days,
            version=int(row["version"]),
            updated_at=row["updated_at"],
        )

    async def update_settings(
        self,
        owner_id: UUID,
        *,
        enabled: bool,
        retention_days: int,
        expected_version: int | None = None,
        trace_id: UUID | str | None = None,
    ) -> CaptureConfigView:
        if not isinstance(enabled, bool):
            raise ContextCaptureInvalid("enabled must be a boolean")
        if (
            isinstance(retention_days, bool)
            or not isinstance(retention_days, int)
            or not (self._config.min_days <= retention_days <= self._config.max_days)
        ):
            raise ContextCaptureInvalid("retention_days is out of range")
        if expected_version is not None and (
            isinstance(expected_version, bool)
            or not isinstance(expected_version, int)
            or expected_version < 0
        ):
            raise ContextCaptureInvalid(
                "expected_version must be a non-negative integer"
            )
        resolved_trace_id = _resolve_trace_id(trace_id)
        now = datetime.now(UTC)
        async with self._connection() as session, session.begin():
            row = (
                await session.execute(
                    select(settings.c.version)
                    .where(
                        settings.c.scope == self.SETTINGS_SCOPE,
                        settings.c.key == self.SETTINGS_KEY,
                    )
                    .with_for_update()
                )
            ).first()
            current_version = 0 if row is None else int(row[0])
            if expected_version is not None and expected_version != current_version:
                raise ContextCaptureConflict("context_capture_version_conflict")
            next_version = current_version + 1
            values = {
                "value": {"enabled": enabled, "retention_days": retention_days},
                "schema_version": 1,
                "version": next_version,
                "updated_at": now,
            }
            if row is None:
                try:
                    await session.execute(
                        pg_insert(settings).values(
                            scope=self.SETTINGS_SCOPE,
                            key=self.SETTINGS_KEY,
                            **values,
                        )
                    )
                except IntegrityError:
                    raise ContextCaptureConflict("capture settings conflict") from None
            else:
                await session.execute(
                    update(settings)
                    .where(
                        settings.c.scope == self.SETTINGS_SCOPE,
                        settings.c.key == self.SETTINGS_KEY,
                    )
                    .values(**values)
                )
            await session.execute(
                auth_audit.insert().values(
                    event="diagnostics.capture_settings_updated",
                    outcome="ok",
                    trace_id=resolved_trace_id,
                    occurred_at=func.clock_timestamp(),
                    actor_id=owner_id,
                    target_id="context_capture",
                    status_code=200,
                )
            )
        return CaptureConfigView(
            enabled=enabled,
            retention_days=retention_days,
            default_retention_days=self._config.default_days,
            min_retention_days=self._config.min_days,
            max_retention_days=self._config.max_days,
            version=next_version,
            updated_at=now,
        )

    async def storage_summary(self, owner_id: UUID) -> CaptureStorageSummaryView:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(
                            func.count().label("capture_count"),
                            func.coalesce(
                                func.sum(
                                    func.octet_length(
                                        context_capture.c.components_cipher
                                    )
                                ),
                                0,
                            ).label("total_bytes"),
                            func.min(context_capture.c.started_at).label(
                                "oldest_captured_at"
                            ),
                        ).where(
                            context_capture.c.owner_id == owner_id,
                            context_capture.c.deleted_at.is_(None),
                        )
                    )
                )
                .mappings()
                .one()
            )
        return CaptureStorageSummaryView(
            capture_count=int(row["capture_count"]),
            total_bytes=int(row["total_bytes"]),
            oldest_captured_at=row["oldest_captured_at"],
        )

    async def delete_all(
        self,
        owner_id: UUID,
        *,
        trace_id: UUID | str | None = None,
        now: datetime | None = None,
    ) -> CaptureDeleteResultView:
        resolved_trace_id = _resolve_trace_id(trace_id)
        timestamp = now or datetime.now(UTC)
        async with self._connection() as session, session.begin():
            rows = (
                (
                    await session.execute(
                        update(context_capture)
                        .where(
                            context_capture.c.owner_id == owner_id,
                            context_capture.c.deleted_at.is_(None),
                        )
                        .values(
                            deleted_at=timestamp,
                            components_cipher=b"",
                            recalled_memory_ids=[],
                        )
                        .returning(context_capture.c.id, context_capture.c.character_id)
                    )
                )
                .mappings()
                .all()
            )
            deleted_count = len(rows)
            await _write_capture_tombstones(session, rows, timestamp)
            await session.execute(
                auth_audit.insert().values(
                    event="diagnostics.captures_deleted_all",
                    outcome="ok",
                    trace_id=resolved_trace_id,
                    occurred_at=func.clock_timestamp(),
                    actor_id=owner_id,
                    target_id="context_capture",
                    status_code=200,
                )
            )
        return CaptureDeleteResultView(deleted_count=deleted_count)

    async def cleanup_expired(self, owner_id: UUID, now: datetime) -> int:
        """Emit safe retention cleanup telemetry around capture TTL cleanup.

        Events record only aggregate counts, allow-listed stage/outcome/reason
        codes and a monotonic duration. Deleted content, paths and record or
        conversation identifiers are never included, and events never claim
        external provider or immediate all-backup deletion
        (``external_deletion_guaranteed`` is always ``False``).
        """
        timer = MonotonicTimer()
        try:
            current = await self.get_settings(owner_id)
            cutoff = now - timedelta(days=current.retention_days)
            async with self._connection() as session, session.begin():
                rows = (
                    (
                        await session.execute(
                            update(context_capture)
                            .where(
                                context_capture.c.owner_id == owner_id,
                                context_capture.c.deleted_at.is_(None),
                                context_capture.c.started_at <= cutoff,
                            )
                            .values(
                                deleted_at=now,
                                components_cipher=b"",
                                recalled_memory_ids=[],
                            )
                            .returning(
                                context_capture.c.id, context_capture.c.character_id
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                await _write_capture_tombstones(session, rows, now)
                deleted_count = len(rows)
        except Exception as error:
            _, reason = classify_exception(error)
            _emit_retention_cleanup(
                stage="context_capture_ttl",
                event="retention.cleanup.failed",
                outcome="failed",
                reason=reason,
                duration_ms=timer.stop(),
                processed_count=0,
                deleted_count=0,
                deletion_scope={"captures": 0},
            )
            raise
        _emit_retention_cleanup(
            stage="context_capture_ttl",
            event="retention.cleanup.finished",
            outcome="ok",
            reason="completed",
            duration_ms=timer.stop(),
            processed_count=deleted_count,
            deleted_count=deleted_count,
            deletion_scope={"captures": deleted_count},
        )
        return deleted_count

    @staticmethod
    def _base_step_values(step: CaptureStepRecord) -> dict[str, object]:
        return {
            "id": step.id,
            "owner_id": step.owner_id,
            "stream_kind": step.stream_kind,
            "stream_id": step.stream_id,
            "turn_id": step.turn_id,
            "trace_id": step.trace_id,
            "request_id": step.request_id,
            "model": step.model,
            "provider_id": step.provider_id,
            "provider_key": step.provider_key,
            "core_prompt_version": step.core_prompt_version,
            "prompt_hash": step.prompt_hash,
            "character_id": step.character_id,
            "character_name": step.character_name,
            "bundle_version": step.bundle_version,
            "outcome": step.outcome,
            "error_code": step.error_code,
            "started_at": step.started_at,
            "ended_at": step.ended_at,
            "input_tokens": step.usage.input_tokens,
            "output_tokens": step.usage.output_tokens,
            "total_tokens": step.usage.total_tokens,
            "usage_measured": step.usage.measured,
            "pricing_version": step.usage.pricing_version,
            "recalled_memory_ids": list(step.recalled_memory_ids),
        }

    async def record(self, step: CaptureStepRecord) -> None:
        prepared = prepare_capture_payload(
            step.components, step_max_bytes=self._step_max_bytes
        )
        try:
            cipher, key_version = self._cipher.encrypt(
                prepared.encoded_json, self._binding(step.id)
            )
        except KeyError, ValueError, OSError:
            raise ContextCaptureUnavailable("encryption_unavailable") from None
        values = self._base_step_values(step)
        values.update(
            components_cipher=cipher,
            key_version=key_version,
            capture_status="captured",
            missing_reason=None,
            truncated=prepared.truncated,
            truncation_reason=prepared.truncation_reason,
            stored_bytes=prepared.stored_bytes,
        )
        async with self._connection() as session, session.begin():
            await session.execute(select(func.pg_advisory_xact_lock(8162294)))
            await session.execute(
                pg_insert(context_capture)
                .values(**values)
                .on_conflict_do_nothing(index_elements=["id"])
            )
            total = await session.scalar(
                select(
                    func.coalesce(func.sum(context_capture.c.stored_bytes), 0)
                ).where(
                    context_capture.c.owner_id == step.owner_id,
                    context_capture.c.deleted_at.is_(None),
                )
            )
            excess = int(total or 0) - self._total_max_bytes
            if excess > 0:
                candidates = (
                    await session.execute(
                        select(
                            context_capture.c.id,
                            context_capture.c.stored_bytes,
                        )
                        .where(
                            context_capture.c.owner_id == step.owner_id,
                            context_capture.c.deleted_at.is_(None),
                            context_capture.c.id != step.id,
                            context_capture.c.capture_status == "captured",
                            context_capture.c.stored_bytes > 0,
                        )
                        .order_by(
                            context_capture.c.started_at.asc(),
                            context_capture.c.id.asc(),
                        )
                    )
                ).all()
                evict_ids: list[UUID] = []
                freed = 0
                for candidate_id, stored_bytes in candidates:
                    evict_ids.append(candidate_id)
                    freed += int(stored_bytes)
                    if freed >= excess:
                        break
                if evict_ids:
                    deleted_at = datetime.now(UTC)
                    evicted = (
                        (
                            await session.execute(
                                delete(context_capture)
                                .where(context_capture.c.id.in_(evict_ids))
                                .returning(
                                    context_capture.c.id,
                                    context_capture.c.character_id,
                                )
                            )
                        )
                        .mappings()
                        .all()
                    )
                    await _write_capture_tombstones(session, evicted, deleted_at)

    async def record_missing(
        self,
        step: CaptureStepRecord,
        *,
        reason: CaptureMissingReason,
    ) -> None:
        values = self._base_step_values(step)
        values.update(
            components_cipher=None,
            key_version=None,
            capture_status="missing",
            missing_reason=reason,
            truncated=False,
            truncation_reason=None,
            stored_bytes=0,
        )
        async with self._connection() as session, session.begin():
            await session.execute(
                pg_insert(context_capture)
                .values(**values)
                .on_conflict_do_nothing(index_elements=["id"])
            )

    def _decrypt_components(self, row) -> list[CaptureComponentView]:
        raw = self._cipher.decrypt(
            row["components_cipher"],
            row["key_version"],
            self._binding(row["id"]),
        )
        try:
            payload = json.loads(raw)
        except TypeError, ValueError:
            raise ContextCaptureUnavailable("corrupt_payload") from None
        if not isinstance(payload, dict) or payload.get("schema_version") != 1:
            raise ContextCaptureUnavailable("corrupt_payload")
        items = payload.get("components")
        if not isinstance(items, list):
            raise ContextCaptureUnavailable("corrupt_payload")
        components: list[CaptureComponentView] = []
        for item in items:
            if not isinstance(item, dict):
                raise ContextCaptureUnavailable("corrupt_payload")
            try:
                components.append(CaptureComponentView.model_validate(item))
            except ValueError:
                raise ContextCaptureUnavailable("corrupt_payload") from None
        return components

    def _step_view(
        self,
        row,
        *,
        include_bodies: bool,
        redact_bodies: bool = False,
    ) -> CaptureStepView:
        if row["capture_status"] == "missing":
            components: list[CaptureComponentView] = []
            capture_status: CaptureStatus = "missing"
            missing_reason = row["missing_reason"]
            truncated = False
            truncation_reason = None
            stored_bytes = 0
        else:
            components = self._decrypt_components(row)
            if redact_bodies:
                components = [
                    component.model_copy(
                        update={"body": _redacted_body(component.body)}
                    )
                    for component in components
                ]
            elif not include_bodies:
                components = [
                    component.model_copy(update={"body": None})
                    for component in components
                ]
            capture_status = "captured"
            missing_reason = None
            truncated = row["truncated"]
            truncation_reason = row["truncation_reason"]
            stored_bytes = row["stored_bytes"]
        character_name = None if redact_bodies else row["character_name"]
        return CaptureStepView(
            id=row["id"],
            request_id=row["request_id"],
            trace_id=row["trace_id"],
            turn_id=row["turn_id"],
            stream_kind=row["stream_kind"],
            stream_id=row["stream_id"],
            started_at=row["started_at"],
            ended_at=row["ended_at"],
            outcome=row["outcome"],
            error_code=row["error_code"],
            capture_status=capture_status,
            missing_reason=missing_reason,
            truncated=truncated,
            truncation_reason=truncation_reason,
            stored_bytes=stored_bytes,
            model=row["model"],
            provider_id=row["provider_id"],
            provider_key=row["provider_key"],
            usage=CaptureUsageView(
                input_tokens=row["input_tokens"],
                output_tokens=row["output_tokens"],
                total_tokens=row["total_tokens"],
                measured=row["usage_measured"],
                pricing_version=row["pricing_version"],
            ),
            settings=CaptureSettingsView(
                core_prompt_version=row["core_prompt_version"],
                prompt_hash=row["prompt_hash"],
                character_id=row["character_id"],
                character_name=character_name,
                bundle_version=row["bundle_version"],
                model=row["model"],
                provider_id=row["provider_id"],
                provider_key=row["provider_key"],
            ),
            components=components,
        )

    async def _latest_characters(
        self,
        session: AsyncSession,
        owner_id: UUID,
        keys: list[tuple[str, UUID]],
    ) -> dict[tuple[str, UUID], CaptureCharacterView]:
        if not keys:
            return {}
        rows = (
            (
                await session.execute(
                    select(
                        context_capture.c.stream_kind,
                        context_capture.c.stream_id,
                        context_capture.c.character_id,
                        context_capture.c.character_name,
                        context_capture.c.bundle_version,
                    )
                    .where(
                        context_capture.c.owner_id == owner_id,
                        context_capture.c.deleted_at.is_(None),
                        tuple_(
                            context_capture.c.stream_kind,
                            context_capture.c.stream_id,
                        ).in_(keys),
                    )
                    .ext(
                        distinct_on(
                            context_capture.c.stream_kind,
                            context_capture.c.stream_id,
                        )
                    )
                    .order_by(
                        context_capture.c.stream_kind,
                        context_capture.c.stream_id,
                        context_capture.c.started_at.desc(),
                        context_capture.c.id.desc(),
                    )
                )
            )
            .mappings()
            .all()
        )
        result: dict[tuple[str, UUID], CaptureCharacterView] = {}
        for row in rows:
            if row["character_id"] is None:
                continue
            result[(row["stream_kind"], row["stream_id"])] = CaptureCharacterView(
                id=row["character_id"],
                name=row["character_name"],
                bundle_version=row["bundle_version"],
            )
        return result

    async def _stream_summary(
        self,
        session: AsyncSession,
        owner_id: UUID,
        kind: CaptureStreamKind,
        stream_id: UUID,
    ) -> CaptureStreamSummary:
        row = (
            (
                await session.execute(
                    select(
                        func.count().label("step_count"),
                        func.min(context_capture.c.started_at).label(
                            "first_captured_at"
                        ),
                        func.max(context_capture.c.ended_at).label("last_captured_at"),
                    ).where(
                        context_capture.c.owner_id == owner_id,
                        context_capture.c.stream_kind == kind,
                        context_capture.c.stream_id == stream_id,
                        context_capture.c.deleted_at.is_(None),
                    )
                )
            )
            .mappings()
            .first()
        )
        if row is None or int(row["step_count"]) == 0:
            raise ContextCaptureMissing
        characters = await self._latest_characters(
            session, owner_id, [(kind, stream_id)]
        )
        return CaptureStreamSummary(
            kind=kind,
            stream_id=stream_id,
            character=characters.get((kind, stream_id)),
            step_count=int(row["step_count"]),
            first_captured_at=row["first_captured_at"],
            last_captured_at=row["last_captured_at"],
        )

    async def streams(
        self,
        owner_id: UUID,
        *,
        kind: CaptureStreamKind | None = None,
        limit: int = 50,
        after: int = 0,
    ) -> CaptureStreamPage:
        async with self._connection() as session:
            query = (
                select(
                    context_capture.c.stream_kind,
                    context_capture.c.stream_id,
                    func.count().label("step_count"),
                    func.min(context_capture.c.started_at).label("first_captured_at"),
                    func.max(context_capture.c.ended_at).label("last_captured_at"),
                )
                .where(
                    context_capture.c.owner_id == owner_id,
                    context_capture.c.deleted_at.is_(None),
                )
                .group_by(context_capture.c.stream_kind, context_capture.c.stream_id)
                .order_by(
                    func.max(context_capture.c.ended_at).desc(),
                    context_capture.c.stream_id.desc(),
                )
                .offset(after)
                .limit(limit + 1)
            )
            if kind is not None:
                query = query.where(context_capture.c.stream_kind == kind)
            rows = (await session.execute(query)).mappings().all()
            page_rows = rows[:limit]
            characters = await self._latest_characters(
                session,
                owner_id,
                [(row["stream_kind"], row["stream_id"]) for row in page_rows],
            )
            items = [
                CaptureStreamSummary(
                    kind=row["stream_kind"],
                    stream_id=row["stream_id"],
                    character=characters.get((row["stream_kind"], row["stream_id"])),
                    step_count=int(row["step_count"]),
                    first_captured_at=row["first_captured_at"],
                    last_captured_at=row["last_captured_at"],
                )
                for row in page_rows
            ]
            return CaptureStreamPage(
                items=items,
                next_cursor=after + limit if len(rows) > limit else None,
            )

    async def steps(
        self,
        owner_id: UUID,
        kind: CaptureStreamKind,
        stream_id: UUID,
        *,
        include_bodies: bool = False,
    ) -> CaptureStepsView:
        async with self._connection() as session:
            summary = await self._stream_summary(session, owner_id, kind, stream_id)
            rows = (
                (
                    await session.execute(
                        select(context_capture)
                        .where(
                            context_capture.c.owner_id == owner_id,
                            context_capture.c.stream_kind == kind,
                            context_capture.c.stream_id == stream_id,
                            context_capture.c.deleted_at.is_(None),
                        )
                        .order_by(
                            context_capture.c.started_at,
                            context_capture.c.id,
                        )
                    )
                )
                .mappings()
                .all()
            )
            return CaptureStepsView(
                stream=summary,
                steps=[
                    self._step_view(row, include_bodies=include_bodies) for row in rows
                ],
            )

    async def step(
        self,
        owner_id: UUID,
        kind: CaptureStreamKind,
        stream_id: UUID,
        step_id: UUID,
        *,
        include_bodies: bool = True,
    ) -> CaptureStepView:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(context_capture).where(
                            context_capture.c.owner_id == owner_id,
                            context_capture.c.stream_kind == kind,
                            context_capture.c.stream_id == stream_id,
                            context_capture.c.id == step_id,
                            context_capture.c.deleted_at.is_(None),
                        )
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                raise ContextCaptureMissing
            return self._step_view(row, include_bodies=include_bodies)

    async def _audit_export(
        self,
        session: AsyncSession,
        owner_id: UUID,
        kind: CaptureStreamKind,
        stream_id: UUID,
        *,
        redacted: bool,
        trace_id: UUID,
    ) -> None:
        await session.execute(
            pg_insert(auth_audit).values(
                event="diagnostics.context_exported",
                outcome="ok",
                trace_id=trace_id,
                occurred_at=func.clock_timestamp(),
                actor_id=owner_id,
                session_id=None,
                target_id=_export_target_id(kind, stream_id, redacted=redacted),
                status_code=200,
                error_code=None,
            )
        )

    async def export(
        self,
        owner_id: UUID,
        kind: CaptureStreamKind,
        stream_id: UUID,
        *,
        redacted: bool = False,
        trace_id: UUID | None = None,
    ) -> CaptureExportView:
        async with self._connection() as session, session.begin():
            summary = await self._stream_summary(session, owner_id, kind, stream_id)
            if redacted and summary.character is not None:
                summary = summary.model_copy(
                    update={
                        "character": summary.character.model_copy(update={"name": None})
                    }
                )
            rows = (
                (
                    await session.execute(
                        select(context_capture)
                        .where(
                            context_capture.c.owner_id == owner_id,
                            context_capture.c.stream_kind == kind,
                            context_capture.c.stream_id == stream_id,
                            context_capture.c.deleted_at.is_(None),
                        )
                        .order_by(
                            context_capture.c.started_at,
                            context_capture.c.id,
                        )
                    )
                )
                .mappings()
                .all()
            )
            view = CaptureExportView(
                format_version=1,
                exported_at=datetime.now(UTC),
                redacted=redacted,
                stream=summary,
                steps=[
                    self._step_view(
                        row,
                        include_bodies=True,
                        redact_bodies=redacted,
                    )
                    for row in rows
                ],
            )
            await self._audit_export(
                session,
                owner_id,
                kind,
                stream_id,
                redacted=view.redacted,
                trace_id=trace_id or uuid4(),
            )
            return view
