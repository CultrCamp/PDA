"""Backup manifest and restore verification for the normalized auth store.

Implements FR-12.70 / FR-12.100 backup restore protection. A restore compares
the restored revocation ledger and audit continuity against a known backup
manifest. When the ledger can be proven complete, revocations are replayed
idempotently; otherwise the fail-closed restore guard invalidates every
session, device, device key, challenge and setup token while preserving the
existing owner and passkey credentials.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError

from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_devices import (
    AuthAuditRecord,
    AuthMetaRecord,
    RevocationRecord,
)
from pda_persistence.auth_store import NormalizedAuthTx
from pda_persistence.db import affected_rows
from pda_persistence.schema import (
    auth_audit,
    auth_challenge,
    auth_meta,
    recovery_code,
    session_token,
)

_REVOCATION_PAGE_SIZE = 500
_ALLOWED_REVOCATION_TYPES = frozenset(
    {
        "passkey_credential",
        "device",
        "device_key",
        "auth_session",
        "session_token",
        "auth_challenge",
        "recovery_code",
    }
)


@dataclass(frozen=True, slots=True)
class AuthBackupManifest:
    revocation_high_water: int
    audit_row_count: int
    schema_version: int
    captured_at: datetime
    revocations: list[RevocationRecord] = field(default_factory=list)
    revocation_count: int = 0


@dataclass(frozen=True, slots=True)
class AuthRestoreResult:
    restore_guard_active: bool
    high_water: int
    audit_row_count: int
    replayed_revocations: int = 0
    appended_revocations: int = 0
    revoked_sessions: int = 0
    revoked_devices: int = 0
    revoked_device_keys: int = 0
    revoked_credentials: int = 0
    invalidated_challenges: int = 0
    invalidated_setup_tokens: int = 0
    reason: str | None = None


@dataclass
class _ReplayCounts:
    replayed_revocations: int = 0
    revoked_sessions: int = 0
    revoked_devices: int = 0
    revoked_device_keys: int = 0
    revoked_credentials: int = 0
    invalidated_challenges: int = 0
    invalidated_setup_tokens: int = 0


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _revocation_key(record: RevocationRecord) -> tuple[Any, ...]:
    return (
        record.entity_type,
        record.entity_id,
        record.revoked_at,
        record.reason,
        record.actor,
        record.trace_id,
    )


def _dedupe_revocations(
    restored: Sequence[RevocationRecord],
    external: Sequence[RevocationRecord],
) -> list[RevocationRecord]:
    ordered = sorted(
        [*restored, *external],
        key=lambda record: (record.id, record.entity_type, str(record.entity_id)),
    )
    seen: set[tuple[Any, ...]] = set()
    result: list[RevocationRecord] = []
    for record in ordered:
        key = _revocation_key(record)
        if key in seen:
            continue
        seen.add(key)
        result.append(record)
    return result


async def _count_audit_rows(tx: NormalizedAuthTx) -> int:
    counter = getattr(tx, "count_audit_rows", None)
    if callable(counter):
        return int(await counter())
    devices: Any = tx.devices
    session = getattr(devices, "_session", None)
    if session is not None:
        try:
            count = await session.scalar(select(func.count()).select_from(auth_audit))
        except SQLAlchemyError as exc:
            raise AuthUnavailable from exc
        return int(count or 0)
    state = getattr(devices, "_state", None)
    audits = getattr(state, "audits", None)
    if audits is not None:
        return len(audits)
    raise AuthUnavailable


async def _list_all_revocations(tx: NormalizedAuthTx) -> list[RevocationRecord]:
    records: list[RevocationRecord] = []
    after_id = 0
    while True:
        page = await tx.devices.list_revocations(
            after_id=after_id, limit=_REVOCATION_PAGE_SIZE
        )
        if not page:
            break
        records.extend(page)
        last_id = page[-1].id
        if last_id <= after_id:
            raise AuthUnavailable
        after_id = last_id
        if len(page) < _REVOCATION_PAGE_SIZE:
            break
    return records


async def _ensure_high_water(tx: NormalizedAuthTx, target: int) -> int:
    current = await tx.devices.get_revocation_high_water()
    if current >= target:
        return current
    devices: Any = tx.devices
    session = getattr(devices, "_session", None)
    if session is not None:
        try:
            updated = await session.scalar(
                update(auth_meta)
                .where(auth_meta.c.singleton.is_(True))
                .values(
                    revocation_high_water=func.greatest(
                        auth_meta.c.revocation_high_water, target
                    )
                )
                .returning(auth_meta.c.revocation_high_water)
            )
        except SQLAlchemyError as exc:
            raise AuthUnavailable from exc
        if updated is None:
            raise AuthUnavailable
        return int(updated)
    state = getattr(devices, "_state", None)
    meta = getattr(state, "meta", None)
    if state is None or not isinstance(meta, AuthMetaRecord):
        raise AuthUnavailable
    state.meta = replace(
        meta, revocation_high_water=max(meta.revocation_high_water, target)
    )
    return int(state.meta.revocation_high_water)


async def _invalidate_challenge_by_id(
    tx: NormalizedAuthTx, challenge_id: UUID, *, now: datetime
) -> int:
    credentials: Any = tx.credentials
    session = getattr(credentials, "_session", None)
    if session is not None:
        try:
            result = await session.execute(
                update(auth_challenge)
                .where(
                    auth_challenge.c.id == challenge_id,
                    auth_challenge.c.consumed_at.is_(None),
                )
                .values(consumed_at=now)
            )
        except SQLAlchemyError as exc:
            raise AuthUnavailable from exc
        return affected_rows(result)
    state = getattr(credentials, "_state", None)
    challenges = getattr(state, "challenges", None)
    if challenges is None:
        raise AuthUnavailable
    invalidated = 0
    for key, record in list(challenges.items()):
        if record.id == challenge_id and record.consumed_at is None:
            challenges[key] = replace(record, consumed_at=now)
            invalidated += 1
    return invalidated


async def _revoke_recovery_code_by_id(
    tx: NormalizedAuthTx, code_id: UUID, *, now: datetime
) -> int:
    credentials: Any = tx.credentials
    session = getattr(credentials, "_session", None)
    if session is not None:
        try:
            result = await session.execute(
                update(recovery_code)
                .where(
                    recovery_code.c.id == code_id,
                    recovery_code.c.revoked_at.is_(None),
                    recovery_code.c.used_at.is_(None),
                )
                .values(revoked_at=now)
            )
        except SQLAlchemyError as exc:
            raise AuthUnavailable from exc
        return affected_rows(result)
    state = getattr(credentials, "_state", None)
    codes = getattr(state, "recovery_codes", None)
    if codes is None:
        raise AuthUnavailable
    for key, record in list(codes.items()):
        if (
            record.id == code_id
            and record.revoked_at is None
            and record.used_at is None
        ):
            codes[key] = replace(record, revoked_at=now)
            return 1
    return 0


async def _revoke_session_token_by_id(
    tx: NormalizedAuthTx, token_id: UUID, *, reason: str, now: datetime
) -> int:
    sessions: Any = tx.sessions
    session = getattr(sessions, "_session", None)
    session_id: UUID | None = None
    if session is not None:
        try:
            session_id = await session.scalar(
                select(session_token.c.session_id).where(session_token.c.id == token_id)
            )
        except SQLAlchemyError as exc:
            raise AuthUnavailable from exc
    else:
        tokens = getattr(sessions, "_tokens", None)
        if tokens is None:
            raise AuthUnavailable
        for token in tokens.values():
            if getattr(token, "id", None) == token_id:
                session_id = getattr(token, "session_id", None)
                break
    if session_id is None:
        return 0
    revoked = await tx.sessions.revoke_session(session_id, reason=reason, now=now)
    return 1 if revoked else 0


async def _apply_revocations(
    tx: NormalizedAuthTx,
    records: Sequence[RevocationRecord],
    *,
    now: datetime,
) -> _ReplayCounts:
    counts = _ReplayCounts()
    for record in records:
        counts.replayed_revocations += 1
        entity_type = record.entity_type
        entity_id = record.entity_id
        reason = record.reason
        if entity_type == "auth_session":
            if await tx.sessions.revoke_session(entity_id, reason=reason, now=now):
                counts.revoked_sessions += 1
            counts.invalidated_challenges += await tx.credentials.invalidate_challenges(
                now=now, session_id=entity_id
            )
        elif entity_type == "device":
            if await tx.devices.mark_device_revoked(entity_id, reason=reason, now=now):
                counts.revoked_devices += 1
            revoked_keys = await tx.devices.revoke_device_keys(
                entity_id, reason=reason, now=now
            )
            counts.revoked_device_keys += len(revoked_keys)
            revoked_sessions = await tx.sessions.revoke_sessions_for_device(
                entity_id, reason=reason, now=now
            )
            counts.revoked_sessions += len(revoked_sessions)
            counts.invalidated_challenges += await tx.credentials.invalidate_challenges(
                now=now, device_id=entity_id
            )
        elif entity_type == "device_key":
            if await tx.devices.revoke_device_key(entity_id, reason=reason, now=now):
                counts.revoked_device_keys += 1
        elif entity_type == "passkey_credential":
            status = await tx.credentials.revoke_credential(
                entity_id,
                reason=reason,
                now=now,
                allow_last_active=True,
            )
            if status == "revoked":
                counts.revoked_credentials += 1
            revoked_sessions = await tx.sessions.revoke_sessions_for_credential(
                entity_id, reason=reason, now=now
            )
            counts.revoked_sessions += len(revoked_sessions)
            counts.invalidated_challenges += await tx.credentials.invalidate_challenges(
                now=now, credential_id=entity_id
            )
        elif entity_type == "auth_challenge":
            counts.invalidated_challenges += await _invalidate_challenge_by_id(
                tx, entity_id, now=now
            )
        elif entity_type == "recovery_code":
            await _revoke_recovery_code_by_id(tx, entity_id, now=now)
        elif entity_type == "session_token":
            counts.revoked_sessions += await _revoke_session_token_by_id(
                tx, entity_id, reason=reason, now=now
            )
    return counts


async def _append_missing_revocations(
    tx: NormalizedAuthTx,
    restored: Sequence[RevocationRecord],
    external: Sequence[RevocationRecord],
) -> int:
    existing_keys = {_revocation_key(record) for record in restored}
    appended = 0
    for record in sorted(external, key=lambda item: item.id):
        key = _revocation_key(record)
        if key in existing_keys:
            continue
        await tx.devices.append_revocation(
            entity_type=record.entity_type,
            entity_id=record.entity_id,
            reason=record.reason,
            actor=record.actor,
            trace_id=record.trace_id,
            now=_as_utc(record.revoked_at),
        )
        existing_keys.add(key)
        appended += 1
    return appended


def _restore_failure_reason(
    *,
    restored_meta: AuthMetaRecord,
    restored_ledger: Sequence[RevocationRecord],
    external: Sequence[RevocationRecord],
    known_high_water: int | None,
    expected_audit_count: int | None,
    audit_row_count: int,
    expected_revocation_count: int | None,
) -> str | None:
    if restored_meta.restore_guard_at is not None:
        return "restore_guard_active"
    if known_high_water is None:
        return "high_water_unproven"
    if expected_audit_count is None:
        return "audit_count_unproven"
    if (
        known_high_water < 0
        or expected_audit_count < 0
        or (expected_revocation_count is not None and expected_revocation_count < 0)
    ):
        return "verification_input_invalid"
    if audit_row_count < expected_audit_count:
        return "audit_count_regressed"
    if (
        expected_revocation_count is not None
        and len(restored_ledger) < expected_revocation_count
    ):
        return "restored_ledger_incomplete"
    restored_high_water = restored_meta.revocation_high_water
    if restored_high_water < 0:
        return "restored_ledger_inconsistent"
    max_restored_id = max((record.id for record in restored_ledger), default=0)
    if max_restored_id != restored_high_water:
        return "restored_ledger_inconsistent"
    external_ids = [record.id for record in external]
    if any(identifier <= 0 for identifier in external_ids):
        return "external_ledger_unverifiable"
    if len(set(external_ids)) != len(external_ids):
        return "external_ledger_unverifiable"
    if any(record.entity_type not in _ALLOWED_REVOCATION_TYPES for record in external):
        return "external_ledger_unverifiable"
    restored_by_id = {record.id: record for record in restored_ledger}
    for record in external:
        existing = restored_by_id.get(record.id)
        if existing is not None and _revocation_key(existing) != _revocation_key(
            record
        ):
            return "external_ledger_mismatch"
    required_high_water = max(
        known_high_water,
        restored_high_water,
        max(external_ids, default=0),
    )
    if restored_high_water < required_high_water:
        external_id_set = set(external_ids)
        if any(
            identifier not in external_id_set
            for identifier in range(restored_high_water + 1, required_high_water + 1)
        ):
            return "revocation_ledger_incomplete"
    return None


async def capture_auth_backup_manifest(
    tx: NormalizedAuthTx,
    *,
    now: datetime | None = None,
    include_revocations: bool = True,
) -> AuthBackupManifest:
    """Capture the auth metadata and ledger snapshot needed for restore checks."""
    meta = await tx.devices.get_auth_meta()
    audit_row_count = await _count_audit_rows(tx)
    revocations = await _list_all_revocations(tx) if include_revocations else []
    captured_at = datetime.now(UTC) if now is None else _as_utc(now)
    return AuthBackupManifest(
        revocation_high_water=meta.revocation_high_water,
        audit_row_count=audit_row_count,
        schema_version=meta.schema_version,
        captured_at=captured_at,
        revocations=revocations,
        revocation_count=len(revocations),
    )


async def is_restore_guard_active(tx: NormalizedAuthTx) -> bool:
    meta = await tx.devices.get_auth_meta()
    return meta.restore_guard_at is not None


async def _activate_restore_guard(
    tx: NormalizedAuthTx,
    *,
    restored_ledger: Sequence[RevocationRecord],
    external: Sequence[RevocationRecord],
    now: datetime,
    trace_id: UUID,
    actor: str,
    reason: str,
    preserve_guard_at: datetime | None = None,
) -> AuthRestoreResult:
    if preserve_guard_at is None:
        await tx.devices.set_restore_guard(now=now)
    counts = await _apply_revocations(
        tx, _dedupe_revocations(restored_ledger, external), now=now
    )
    owner = await tx.devices.lock_owner()
    if owner is not None:
        revoked_sessions = await tx.sessions.revoke_all_sessions(
            owner.id, reason="restore_guard", now=now
        )
        counts.revoked_sessions += len(revoked_sessions)
        for device in await tx.devices.list_devices(owner.id):
            if await tx.devices.mark_device_revoked(
                device.id, reason="restore_guard", now=now
            ):
                counts.revoked_devices += 1
            revoked_keys = await tx.devices.revoke_device_keys(
                device.id, reason="restore_guard", now=now
            )
            counts.revoked_device_keys += len(revoked_keys)
    counts.invalidated_challenges += await tx.credentials.invalidate_challenges(
        now=now, all_challenges=True
    )
    counts.invalidated_setup_tokens = await tx.credentials.invalidate_setup_tokens(
        now=now
    )
    await tx.append_audit(
        AuthAuditRecord(
            event="auth.restore_guard_activated",
            outcome="ok",
            trace_id=trace_id,
            occurred_at=now,
            actor_id=owner.id if owner is not None else None,
            status_code=200,
            reason=f"{reason}:{actor}" if actor else reason,
        )
    )
    return AuthRestoreResult(
        restore_guard_active=True,
        high_water=await tx.devices.get_revocation_high_water(),
        audit_row_count=await _count_audit_rows(tx),
        replayed_revocations=counts.replayed_revocations,
        revoked_sessions=counts.revoked_sessions,
        revoked_devices=counts.revoked_devices,
        revoked_device_keys=counts.revoked_device_keys,
        revoked_credentials=counts.revoked_credentials,
        invalidated_challenges=counts.invalidated_challenges,
        invalidated_setup_tokens=counts.invalidated_setup_tokens,
        reason=reason,
    )


async def verify_and_apply_auth_restore(
    tx: NormalizedAuthTx,
    *,
    known_high_water: int | None,
    external_revocations: Sequence[RevocationRecord],
    expected_audit_count: int | None,
    now: datetime,
    trace_id: UUID,
    actor: str,
    expected_revocation_count: int | None = None,
) -> AuthRestoreResult:
    """Verify a restored auth database and replay revocations or enter guard."""
    now = _as_utc(now)
    external = sorted(
        external_revocations,
        key=lambda record: (record.id, record.entity_type, str(record.entity_id)),
    )
    restored_meta = await tx.devices.get_auth_meta()
    restored_ledger = await _list_all_revocations(tx)
    audit_row_count = await _count_audit_rows(tx)
    failure_reason = _restore_failure_reason(
        restored_meta=restored_meta,
        restored_ledger=restored_ledger,
        external=external,
        known_high_water=known_high_water,
        expected_audit_count=expected_audit_count,
        audit_row_count=audit_row_count,
        expected_revocation_count=expected_revocation_count,
    )
    if failure_reason is not None:
        return await _activate_restore_guard(
            tx,
            restored_ledger=restored_ledger,
            external=external,
            now=now,
            trace_id=trace_id,
            actor=actor,
            reason=failure_reason,
            preserve_guard_at=restored_meta.restore_guard_at,
        )
    assert known_high_water is not None
    owner = await tx.devices.get_owner()
    counts = await _apply_revocations(
        tx, _dedupe_revocations(restored_ledger, external), now=now
    )
    appended = await _append_missing_revocations(tx, restored_ledger, external)
    required_high_water = max(
        known_high_water,
        restored_meta.revocation_high_water,
        max((record.id for record in external), default=0),
    )
    high_water = await _ensure_high_water(tx, required_high_water)
    await tx.append_audit(
        AuthAuditRecord(
            event="auth.restore_verified",
            outcome="ok",
            trace_id=trace_id,
            occurred_at=now,
            actor_id=owner.id if owner is not None else None,
            status_code=200,
            reason=actor,
        )
    )
    return AuthRestoreResult(
        restore_guard_active=False,
        high_water=high_water,
        audit_row_count=await _count_audit_rows(tx),
        replayed_revocations=counts.replayed_revocations,
        appended_revocations=appended,
        revoked_sessions=counts.revoked_sessions,
        revoked_devices=counts.revoked_devices,
        revoked_device_keys=counts.revoked_device_keys,
        revoked_credentials=counts.revoked_credentials,
        invalidated_challenges=counts.invalidated_challenges,
        invalidated_setup_tokens=counts.invalidated_setup_tokens,
    )


async def _deny_restore_guard_clear(
    tx: NormalizedAuthTx,
    *,
    owner_id: UUID,
    session_id: UUID,
    now: datetime,
    trace_id: UUID,
    reason: str,
    status_code: int,
) -> None:
    await tx.append_audit(
        AuthAuditRecord(
            event="auth.restore_guard_clear_denied",
            outcome="denied",
            trace_id=trace_id,
            occurred_at=now,
            actor_id=owner_id,
            session_id=session_id,
            status_code=status_code,
            error_code=reason,
            reason=reason,
        )
    )


async def clear_restore_guard_after_uv(
    tx: NormalizedAuthTx,
    *,
    owner_id: UUID,
    session_id: UUID,
    now: datetime,
    trace_id: UUID,
    uv_freshness_seconds: int = 300,
) -> None:
    """Clear the restore guard after the owner proved fresh UV with a passkey."""
    now = _as_utc(now)
    if not await is_restore_guard_active(tx):
        await _deny_restore_guard_clear(
            tx,
            owner_id=owner_id,
            session_id=session_id,
            now=now,
            trace_id=trace_id,
            reason="restore_guard_not_active",
            status_code=409,
        )
        raise ValueError("restore_guard_not_active")
    owner = await tx.devices.lock_owner()
    if owner is None or owner.id != owner_id:
        raise AuthUnavailable
    active_credentials = await tx.credentials.list_credentials(
        owner_id, active_only=True
    )
    if not active_credentials:
        raise AuthUnavailable
    session = await tx.sessions.lock_session(session_id)
    if (
        session is None
        or session.owner_id != owner_id
        or session.revoked_at is not None
        or session.recovery
        or session.last_verified_at is None
    ):
        await _deny_restore_guard_clear(
            tx,
            owner_id=owner_id,
            session_id=session_id,
            now=now,
            trace_id=trace_id,
            reason="uv_reauth_required",
            status_code=401,
        )
        raise ValueError("uv_reauth_required")
    verified_at = _as_utc(session.last_verified_at)
    elapsed_seconds = (now - verified_at).total_seconds()
    if not 0 <= elapsed_seconds < uv_freshness_seconds:
        await _deny_restore_guard_clear(
            tx,
            owner_id=owner_id,
            session_id=session_id,
            now=now,
            trace_id=trace_id,
            reason="uv_reauth_required",
            status_code=401,
        )
        raise ValueError("uv_reauth_required")
    await tx.devices.clear_restore_guard()
    await tx.append_audit(
        AuthAuditRecord(
            event="auth.restore_guard_cleared",
            outcome="ok",
            trace_id=trace_id,
            occurred_at=now,
            actor_id=owner_id,
            session_id=session_id,
            status_code=200,
            reason="uv_passkey_verified",
        )
    )
