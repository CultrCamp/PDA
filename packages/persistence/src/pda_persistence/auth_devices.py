"""Normalized authentication device, device key, revocation and meta operations.

All operations are storage primitives for the normalized auth schema (#466).
Callers pass every timestamp explicitly so database and request decisions share
one UTC clock. SQLAlchemy errors are translated to ``AuthUnavailable`` so the
auth boundary remains fail-closed.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import wraps
from typing import Any, Concatenate, Literal, Protocol
from uuid import UUID

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_persistence.auth import AuthUnavailable
from pda_persistence.db import session_scope
from pda_persistence.schema import (
    auth_audit,
    auth_meta,
    auth_revocation,
    owner,
)
from pda_persistence.schema import device as device_table
from pda_persistence.schema import device_key as device_key_table


@dataclass(frozen=True)
class OwnerRecord:
    id: UUID
    display_name: str | None
    created_at: datetime
    updated_at: datetime | None


@dataclass(frozen=True)
class AuthMetaRecord:
    schema_version: int = 1
    revocation_high_water: int = 0
    restore_guard_at: datetime | None = None


@dataclass(frozen=True)
class AuthAuditRecord:
    event: str
    outcome: Literal["ok", "denied"]
    trace_id: UUID
    occurred_at: datetime
    actor_id: UUID | None = None
    session_id: UUID | None = None
    target_id: str | None = None
    status_code: int | None = None
    error_code: str | None = None
    device_id: UUID | None = None
    credential_id: str | None = None
    key_id: str | None = None
    assurance_level: int | None = None
    reason: str | None = None


@dataclass(frozen=True)
class RevocationRecord:
    id: int
    entity_type: str
    entity_id: UUID
    revoked_at: datetime
    reason: str
    actor: str
    trace_id: UUID


@dataclass(frozen=True)
class NewDevice:
    id: UUID
    owner_id: UUID
    name: str
    client_type: str
    created_at: datetime
    assurance_level: int = 0
    trust_state: str = "pending"
    trust_established_at: datetime | None = None
    trust_expires_at: datetime | None = None
    capabilities: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DeviceRecord:
    id: UUID
    owner_id: UUID
    name: str
    client_type: str
    assurance_level: int
    trust_state: str
    trust_established_at: datetime | None
    trust_expires_at: datetime | None
    created_at: datetime
    last_seen_at: datetime | None
    last_proof_at: datetime | None
    capabilities: dict[str, Any]
    revoked_at: datetime | None
    revoked_reason: str | None
    version: int


@dataclass(frozen=True)
class NewDeviceKey:
    id: UUID
    device_id: UUID
    key_id: str
    public_key_jwk: dict[str, Any]
    created_at: datetime
    algorithm: str = "ES256"
    protection: str = "unknown"
    expires_at: datetime | None = None
    rotated_from_key_id: UUID | None = None


@dataclass(frozen=True)
class DeviceKeyRecord:
    id: UUID
    device_id: UUID
    key_id: str
    public_key_jwk: dict[str, Any]
    algorithm: str
    protection: str
    created_at: datetime
    last_used_at: datetime | None
    expires_at: datetime | None
    rotated_from_key_id: UUID | None
    retired_at: datetime | None
    revoked_at: datetime | None
    revoked_reason: str | None


_TRUST_STATES = frozenset({"pending", "trusted", "expired", "revoked"})
_TRUST_TARGET_PREDECESSORS: dict[str, tuple[str, ...]] = {
    "trusted": ("pending", "expired"),
    "expired": ("trusted",),
}
_PROTECTIONS = frozenset(
    {"software_non_extractable", "browser_managed", "hardware_backed", "unknown"}
)


def is_device_trust_active(device: DeviceRecord, *, now: datetime) -> bool:
    """Return whether a device may still renew or hold a bound session."""
    return (
        device.trust_state == "trusted"
        and device.revoked_at is None
        and (device.trust_expires_at is None or device.trust_expires_at > now)
    )


def _validate_new_device(device: NewDevice) -> None:
    if not 1 <= len(device.name) <= 120:
        raise AuthUnavailable
    if device.trust_state not in _TRUST_STATES or device.trust_state == "revoked":
        raise AuthUnavailable
    _validate_trust_values(
        assurance_level=device.assurance_level,
        trust_established_at=device.trust_established_at,
        trust_expires_at=device.trust_expires_at,
    )


def _validate_trust_values(
    *,
    assurance_level: int,
    trust_established_at: datetime | None,
    trust_expires_at: datetime | None,
) -> None:
    if not 0 <= assurance_level <= 2:
        raise AuthUnavailable
    if (
        trust_established_at is not None
        and trust_expires_at is not None
        and trust_expires_at <= trust_established_at
    ):
        raise AuthUnavailable


def _validate_new_device_key(key: NewDeviceKey) -> None:
    if key.protection not in _PROTECTIONS:
        raise AuthUnavailable


def _owner_from_row(row: Any) -> OwnerRecord:
    return OwnerRecord(
        id=row["id"],
        display_name=row["display_name"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _meta_from_row(row: Any) -> AuthMetaRecord:
    return AuthMetaRecord(
        schema_version=int(row["schema_version"]),
        revocation_high_water=int(row["revocation_high_water"]),
        restore_guard_at=row["restore_guard_at"],
    )


def _revocation_from_row(row: Any) -> RevocationRecord:
    return RevocationRecord(
        id=int(row["id"]),
        entity_type=row["entity_type"],
        entity_id=row["entity_id"],
        revoked_at=row["revoked_at"],
        reason=row["reason"],
        actor=row["actor"],
        trace_id=row["trace_id"],
    )


def _device_from_row(row: Any) -> DeviceRecord:
    capabilities = row["capabilities"]
    return DeviceRecord(
        id=row["id"],
        owner_id=row["owner_id"],
        name=row["name"],
        client_type=row["client_type"],
        assurance_level=int(row["assurance_level"]),
        trust_state=row["trust_state"],
        trust_established_at=row["trust_established_at"],
        trust_expires_at=row["trust_expires_at"],
        created_at=row["created_at"],
        last_seen_at=row["last_seen_at"],
        last_proof_at=row["last_proof_at"],
        capabilities=dict(capabilities) if capabilities is not None else {},
        revoked_at=row["revoked_at"],
        revoked_reason=row["revoked_reason"],
        version=int(row["version"]),
    )


def _device_key_from_row(row: Any) -> DeviceKeyRecord:
    public_key_jwk = row["public_key_jwk"]
    return DeviceKeyRecord(
        id=row["id"],
        device_id=row["device_id"],
        key_id=row["key_id"],
        public_key_jwk=(dict(public_key_jwk) if public_key_jwk is not None else {}),
        algorithm=row["algorithm"],
        protection=row["protection"],
        created_at=row["created_at"],
        last_used_at=row["last_used_at"],
        expires_at=row["expires_at"],
        rotated_from_key_id=row["rotated_from_key_id"],
        retired_at=row["retired_at"],
        revoked_at=row["revoked_at"],
        revoked_reason=row["revoked_reason"],
    )


class DeviceKeyRevocationMetaOperations(Protocol):
    async def get_owner(self) -> OwnerRecord | None: ...

    async def lock_owner(self) -> OwnerRecord | None: ...

    async def create_owner(
        self,
        owner_id: UUID,
        *,
        now: datetime,
        display_name: str | None = None,
    ) -> bool: ...

    async def get_auth_meta(self) -> AuthMetaRecord: ...

    async def set_restore_guard(self, *, now: datetime) -> None: ...

    async def clear_restore_guard(self) -> None: ...

    async def append_audit(self, audit: AuthAuditRecord) -> None: ...

    async def append_revocation(
        self,
        *,
        entity_type: str,
        entity_id: UUID,
        reason: str,
        actor: str,
        trace_id: UUID,
        now: datetime,
    ) -> int: ...

    async def get_revocation_high_water(self) -> int: ...

    async def list_revocations(
        self, *, after_id: int = 0, limit: int = 100
    ) -> list[RevocationRecord]: ...

    async def insert_device(self, device: NewDevice) -> None: ...

    async def get_device(self, device_id: UUID) -> DeviceRecord | None: ...

    async def lock_device(self, device_id: UUID) -> DeviceRecord | None: ...

    async def list_devices(self, owner_id: UUID) -> list[DeviceRecord]: ...

    async def update_device_trust(
        self,
        device_id: UUID,
        *,
        trust_state: str,
        assurance_level: int,
        trust_established_at: datetime | None,
        trust_expires_at: datetime | None,
        now: datetime,
        expected_version: int,
    ) -> bool: ...

    async def rename_device(
        self, device_id: UUID, *, name: str, now: datetime
    ) -> bool: ...

    async def record_device_seen(
        self, device_id: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool: ...

    async def record_device_proof(
        self, device_id: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool: ...

    async def mark_device_revoked(
        self, device_id: UUID, *, reason: str, now: datetime
    ) -> bool: ...

    async def insert_device_key(self, key: NewDeviceKey) -> bool: ...

    async def get_device_key_by_key_id(self, key_id: str) -> DeviceKeyRecord | None: ...

    async def lock_device_key(self, key_pk: UUID) -> DeviceKeyRecord | None: ...

    async def list_device_keys(
        self, device_id: UUID, *, active_only: bool = False
    ) -> list[DeviceKeyRecord]: ...

    async def record_device_key_use(
        self, key_pk: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool: ...

    async def rotate_device_key(
        self,
        *,
        old_key_pk: UUID,
        new_key: NewDeviceKey,
        now: datetime,
        grace_expires_at: datetime,
    ) -> bool: ...

    async def revoke_device_key(
        self, key_pk: UUID, *, reason: str, now: datetime
    ) -> bool: ...

    async def revoke_device_keys(
        self, device_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]: ...


def _map_sql_errors[**P, R](
    func_: Callable[Concatenate[PostgresDeviceRevocationOps, P], Awaitable[R]],
) -> Callable[Concatenate[PostgresDeviceRevocationOps, P], Awaitable[R]]:
    @wraps(func_)
    async def wrapper(
        self: PostgresDeviceRevocationOps,
        *args: P.args,
        **kwargs: P.kwargs,
    ) -> R:
        try:
            return await func_(self, *args, **kwargs)
        except SQLAlchemyError as exc:
            raise AuthUnavailable from exc

    return wrapper


class PostgresDeviceRevocationOps:
    """Normalized auth operations bound to one caller-owned AsyncSession."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    @_map_sql_errors
    async def get_owner(self) -> OwnerRecord | None:
        row = (
            (
                await self._session.execute(
                    select(owner).where(owner.c.singleton.is_(True)).limit(1)
                )
            )
            .mappings()
            .first()
        )
        return _owner_from_row(row) if row is not None else None

    @_map_sql_errors
    async def lock_owner(self) -> OwnerRecord | None:
        row = (
            (
                await self._session.execute(
                    select(owner)
                    .where(owner.c.singleton.is_(True))
                    .limit(1)
                    .with_for_update()
                )
            )
            .mappings()
            .first()
        )
        return _owner_from_row(row) if row is not None else None

    @_map_sql_errors
    async def create_owner(
        self,
        owner_id: UUID,
        *,
        now: datetime,
        display_name: str | None = None,
    ) -> bool:
        inserted = await self._session.scalar(
            insert(owner)
            .values(
                id=owner_id,
                created_at=now,
                display_name=display_name,
                updated_at=None,
            )
            .on_conflict_do_nothing()
            .returning(owner.c.id)
        )
        return inserted is not None

    @_map_sql_errors
    async def get_auth_meta(self) -> AuthMetaRecord:
        row = (
            (
                await self._session.execute(
                    select(
                        auth_meta.c.schema_version,
                        auth_meta.c.revocation_high_water,
                        auth_meta.c.restore_guard_at,
                    ).where(auth_meta.c.singleton.is_(True))
                )
            )
            .mappings()
            .first()
        )
        if row is None:
            raise AuthUnavailable
        return _meta_from_row(row)

    @_map_sql_errors
    async def set_restore_guard(self, *, now: datetime) -> None:
        updated = await self._session.scalar(
            update(auth_meta)
            .where(auth_meta.c.singleton.is_(True))
            .values(restore_guard_at=now)
            .returning(auth_meta.c.singleton)
        )
        if updated is None:
            raise AuthUnavailable

    @_map_sql_errors
    async def clear_restore_guard(self) -> None:
        updated = await self._session.scalar(
            update(auth_meta)
            .where(auth_meta.c.singleton.is_(True))
            .values(restore_guard_at=None)
            .returning(auth_meta.c.singleton)
        )
        if updated is None:
            raise AuthUnavailable

    @_map_sql_errors
    async def append_audit(self, audit: AuthAuditRecord) -> None:
        await self._session.execute(
            auth_audit.insert().values(
                event=audit.event,
                outcome=audit.outcome,
                trace_id=audit.trace_id,
                occurred_at=audit.occurred_at,
                actor_id=audit.actor_id,
                session_id=audit.session_id,
                target_id=audit.target_id,
                status_code=audit.status_code,
                error_code=audit.error_code,
                device_id=audit.device_id,
                credential_id=audit.credential_id,
                key_id=audit.key_id,
                assurance_level=audit.assurance_level,
                reason=audit.reason,
            )
        )

    @_map_sql_errors
    async def append_revocation(
        self,
        *,
        entity_type: str,
        entity_id: UUID,
        reason: str,
        actor: str,
        trace_id: UUID,
        now: datetime,
    ) -> int:
        locked = await self._session.scalar(
            select(auth_meta.c.singleton)
            .where(auth_meta.c.singleton.is_(True))
            .with_for_update()
        )
        if locked is None:
            raise AuthUnavailable
        revocation_id = await self._session.scalar(
            auth_revocation.insert()
            .values(
                entity_type=entity_type,
                entity_id=entity_id,
                revoked_at=now,
                reason=reason,
                actor=actor,
                trace_id=trace_id,
            )
            .returning(auth_revocation.c.id)
        )
        if revocation_id is None:
            raise AuthUnavailable
        updated = await self._session.scalar(
            update(auth_meta)
            .where(auth_meta.c.singleton.is_(True))
            .values(
                revocation_high_water=func.greatest(
                    auth_meta.c.revocation_high_water, revocation_id
                )
            )
            .returning(auth_meta.c.revocation_high_water)
        )
        if updated is None:
            raise AuthUnavailable
        return int(revocation_id)

    @_map_sql_errors
    async def get_revocation_high_water(self) -> int:
        return (await self.get_auth_meta()).revocation_high_water

    @_map_sql_errors
    async def list_revocations(
        self, *, after_id: int = 0, limit: int = 100
    ) -> list[RevocationRecord]:
        if limit <= 0:
            return []
        rows = (
            (
                await self._session.execute(
                    select(auth_revocation)
                    .where(auth_revocation.c.id > after_id)
                    .order_by(auth_revocation.c.id)
                    .limit(limit)
                )
            )
            .mappings()
            .all()
        )
        return [_revocation_from_row(row) for row in rows]

    @_map_sql_errors
    async def insert_device(self, device: NewDevice) -> None:
        _validate_new_device(device)
        await self._session.execute(
            device_table.insert().values(
                id=device.id,
                owner_id=device.owner_id,
                name=device.name,
                client_type=device.client_type,
                assurance_level=device.assurance_level,
                trust_state=device.trust_state,
                trust_established_at=device.trust_established_at,
                trust_expires_at=device.trust_expires_at,
                created_at=device.created_at,
                last_seen_at=None,
                last_proof_at=None,
                capabilities=device.capabilities,
                revoked_at=None,
                revoked_reason=None,
                version=1,
            )
        )

    @_map_sql_errors
    async def get_device(self, device_id: UUID) -> DeviceRecord | None:
        row = (
            (
                await self._session.execute(
                    select(device_table).where(device_table.c.id == device_id)
                )
            )
            .mappings()
            .first()
        )
        return _device_from_row(row) if row is not None else None

    @_map_sql_errors
    async def lock_device(self, device_id: UUID) -> DeviceRecord | None:
        row = (
            (
                await self._session.execute(
                    select(device_table)
                    .where(device_table.c.id == device_id)
                    .with_for_update()
                )
            )
            .mappings()
            .first()
        )
        return _device_from_row(row) if row is not None else None

    @_map_sql_errors
    async def list_devices(self, owner_id: UUID) -> list[DeviceRecord]:
        rows = (
            (
                await self._session.execute(
                    select(device_table)
                    .where(device_table.c.owner_id == owner_id)
                    .order_by(device_table.c.created_at, device_table.c.id)
                )
            )
            .mappings()
            .all()
        )
        return [_device_from_row(row) for row in rows]

    @_map_sql_errors
    async def update_device_trust(
        self,
        device_id: UUID,
        *,
        trust_state: str,
        assurance_level: int,
        trust_established_at: datetime | None,
        trust_expires_at: datetime | None,
        now: datetime,
        expected_version: int,
    ) -> bool:
        del now
        predecessors = _TRUST_TARGET_PREDECESSORS.get(trust_state)
        if predecessors is None:
            return False
        _validate_trust_values(
            assurance_level=assurance_level,
            trust_established_at=trust_established_at,
            trust_expires_at=trust_expires_at,
        )
        updated = await self._session.scalar(
            update(device_table)
            .where(
                device_table.c.id == device_id,
                device_table.c.version == expected_version,
                device_table.c.trust_state.in_(predecessors),
            )
            .values(
                trust_state=trust_state,
                assurance_level=assurance_level,
                trust_established_at=trust_established_at,
                trust_expires_at=trust_expires_at,
                version=device_table.c.version + 1,
            )
            .returning(device_table.c.id)
        )
        return updated is not None

    @_map_sql_errors
    async def rename_device(self, device_id: UUID, *, name: str, now: datetime) -> bool:
        del now
        if not 1 <= len(name) <= 120:
            raise AuthUnavailable
        updated = await self._session.scalar(
            update(device_table)
            .where(
                device_table.c.id == device_id,
                device_table.c.trust_state != "revoked",
            )
            .values(name=name, version=device_table.c.version + 1)
            .returning(device_table.c.id)
        )
        return updated is not None

    async def _record_device_timestamp(
        self,
        column: Any,
        device_id: UUID,
        *,
        now: datetime,
        min_interval_seconds: int,
    ) -> bool:
        cutoff = now - timedelta(seconds=min_interval_seconds)
        updated = await self._session.scalar(
            update(device_table)
            .where(
                device_table.c.id == device_id,
                device_table.c.trust_state != "revoked",
                or_(column.is_(None), column <= cutoff),
            )
            .values({column: now})
            .returning(device_table.c.id)
        )
        return updated is not None

    @_map_sql_errors
    async def record_device_seen(
        self, device_id: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool:
        return await self._record_device_timestamp(
            device_table.c.last_seen_at,
            device_id,
            now=now,
            min_interval_seconds=min_interval_seconds,
        )

    @_map_sql_errors
    async def record_device_proof(
        self, device_id: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool:
        return await self._record_device_timestamp(
            device_table.c.last_proof_at,
            device_id,
            now=now,
            min_interval_seconds=min_interval_seconds,
        )

    @_map_sql_errors
    async def mark_device_revoked(
        self, device_id: UUID, *, reason: str, now: datetime
    ) -> bool:
        locked = await self.lock_device(device_id)
        if (
            locked is None
            or locked.trust_state == "revoked"
            or locked.revoked_at is not None
        ):
            return False
        updated = await self._session.scalar(
            update(device_table)
            .where(device_table.c.id == device_id)
            .values(
                trust_state="revoked",
                revoked_at=now,
                revoked_reason=reason,
                version=device_table.c.version + 1,
            )
            .returning(device_table.c.id)
        )
        return updated is not None

    @_map_sql_errors
    async def insert_device_key(self, key: NewDeviceKey) -> bool:
        _validate_new_device_key(key)
        inserted = await self._session.scalar(
            insert(device_key_table)
            .values(
                id=key.id,
                device_id=key.device_id,
                key_id=key.key_id,
                public_key_jwk=key.public_key_jwk,
                algorithm=key.algorithm,
                protection=key.protection,
                created_at=key.created_at,
                last_used_at=None,
                expires_at=key.expires_at,
                rotated_from_key_id=key.rotated_from_key_id,
                retired_at=None,
                revoked_at=None,
                revoked_reason=None,
            )
            .on_conflict_do_nothing(index_elements=["key_id"])
            .returning(device_key_table.c.id)
        )
        return inserted is not None

    @_map_sql_errors
    async def get_device_key_by_key_id(self, key_id: str) -> DeviceKeyRecord | None:
        row = (
            (
                await self._session.execute(
                    select(device_key_table).where(device_key_table.c.key_id == key_id)
                )
            )
            .mappings()
            .first()
        )
        return _device_key_from_row(row) if row is not None else None

    @_map_sql_errors
    async def lock_device_key(self, key_pk: UUID) -> DeviceKeyRecord | None:
        row = (
            (
                await self._session.execute(
                    select(device_key_table)
                    .where(device_key_table.c.id == key_pk)
                    .with_for_update()
                )
            )
            .mappings()
            .first()
        )
        return _device_key_from_row(row) if row is not None else None

    @_map_sql_errors
    async def list_device_keys(
        self, device_id: UUID, *, active_only: bool = False
    ) -> list[DeviceKeyRecord]:
        statement = select(device_key_table).where(
            device_key_table.c.device_id == device_id
        )
        if active_only:
            statement = statement.where(
                device_key_table.c.revoked_at.is_(None),
                device_key_table.c.retired_at.is_(None),
            )
        rows = (
            (
                await self._session.execute(
                    statement.order_by(
                        device_key_table.c.created_at,
                        device_key_table.c.id,
                    )
                )
            )
            .mappings()
            .all()
        )
        return [_device_key_from_row(row) for row in rows]

    @_map_sql_errors
    async def record_device_key_use(
        self, key_pk: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool:
        cutoff = now - timedelta(seconds=min_interval_seconds)
        updated = await self._session.scalar(
            update(device_key_table)
            .where(
                device_key_table.c.id == key_pk,
                device_key_table.c.revoked_at.is_(None),
                or_(
                    device_key_table.c.expires_at.is_(None),
                    device_key_table.c.expires_at > now,
                ),
                or_(
                    device_key_table.c.last_used_at.is_(None),
                    device_key_table.c.last_used_at <= cutoff,
                ),
            )
            .values(last_used_at=now)
            .returning(device_key_table.c.id)
        )
        return updated is not None

    @_map_sql_errors
    async def rotate_device_key(
        self,
        *,
        old_key_pk: UUID,
        new_key: NewDeviceKey,
        now: datetime,
        grace_expires_at: datetime,
    ) -> bool:
        _validate_new_device_key(new_key)
        old_device_id = await self._session.scalar(
            select(device_key_table.c.device_id).where(
                device_key_table.c.id == old_key_pk
            )
        )
        if old_device_id is None:
            return False
        device = await self.lock_device(old_device_id)
        if (
            device is None
            or device.trust_state == "revoked"
            or device.revoked_at is not None
        ):
            return False
        old_key = await self.lock_device_key(old_key_pk)
        if (
            old_key is None
            or old_key.device_id != old_device_id
            or old_key.revoked_at is not None
            or old_key.retired_at is not None
        ):
            return False
        if new_key.device_id != old_device_id:
            return False
        inserted = await self._session.scalar(
            insert(device_key_table)
            .values(
                id=new_key.id,
                device_id=new_key.device_id,
                key_id=new_key.key_id,
                public_key_jwk=new_key.public_key_jwk,
                algorithm=new_key.algorithm,
                protection=new_key.protection,
                created_at=new_key.created_at,
                last_used_at=None,
                expires_at=new_key.expires_at,
                rotated_from_key_id=old_key_pk,
                retired_at=None,
                revoked_at=None,
                revoked_reason=None,
            )
            .on_conflict_do_nothing(index_elements=["key_id"])
            .returning(device_key_table.c.id)
        )
        if inserted is None:
            return False
        effective_expiry = (
            grace_expires_at
            if old_key.expires_at is None
            else min(old_key.expires_at, grace_expires_at)
        )
        await self._session.execute(
            update(device_key_table)
            .where(device_key_table.c.id == old_key_pk)
            .values(retired_at=now, expires_at=effective_expiry)
        )
        return True

    @_map_sql_errors
    async def revoke_device_key(
        self, key_pk: UUID, *, reason: str, now: datetime
    ) -> bool:
        updated = await self._session.scalar(
            update(device_key_table)
            .where(
                device_key_table.c.id == key_pk,
                device_key_table.c.revoked_at.is_(None),
            )
            .values(revoked_at=now, revoked_reason=reason)
            .returning(device_key_table.c.id)
        )
        return updated is not None

    @_map_sql_errors
    async def revoke_device_keys(
        self, device_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]:
        result = await self._session.execute(
            update(device_key_table)
            .where(
                device_key_table.c.device_id == device_id,
                device_key_table.c.revoked_at.is_(None),
            )
            .values(revoked_at=now, revoked_reason=reason)
            .returning(device_key_table.c.id)
        )
        return list(result.scalars().all())


class PostgresDeviceRevocationStore:
    """Transaction boundary for normalized auth device operations."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[PostgresDeviceRevocationOps]:
        try:
            async with session_scope(self._sessions) as session, session.begin():
                yield PostgresDeviceRevocationOps(session)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise AuthUnavailable from exc


@dataclass
class _MemoryState:
    owner: OwnerRecord | None = None
    meta: AuthMetaRecord | None = field(
        default_factory=lambda: AuthMetaRecord(
            schema_version=1, revocation_high_water=0, restore_guard_at=None
        )
    )
    devices: dict[UUID, DeviceRecord] = field(default_factory=dict)
    device_keys: dict[UUID, DeviceKeyRecord] = field(default_factory=dict)
    revocations: list[RevocationRecord] = field(default_factory=list)
    audits: list[AuthAuditRecord] = field(default_factory=list)
    next_revocation_id: int = 1


class MemoryDeviceRevocationOps:
    """In-memory adapter with the same semantics as PostgreSQL operations."""

    def __init__(
        self,
        *,
        seed_meta: bool = True,
        _state: _MemoryState | None = None,
    ) -> None:
        if _state is not None:
            self._state = _state
        else:
            state = _MemoryState()
            if not seed_meta:
                state.meta = None
            self._state = state

    @property
    def audit_records(self) -> tuple[AuthAuditRecord, ...]:
        return tuple(self._state.audits)

    def _require_meta(self) -> AuthMetaRecord:
        meta = self._state.meta
        if meta is None:
            raise AuthUnavailable
        return meta

    async def get_owner(self) -> OwnerRecord | None:
        return self._state.owner

    async def lock_owner(self) -> OwnerRecord | None:
        return self._state.owner

    async def create_owner(
        self,
        owner_id: UUID,
        *,
        now: datetime,
        display_name: str | None = None,
    ) -> bool:
        if self._state.owner is not None:
            return False
        self._state.owner = OwnerRecord(
            id=owner_id,
            display_name=display_name,
            created_at=now,
            updated_at=None,
        )
        return True

    async def get_auth_meta(self) -> AuthMetaRecord:
        return self._require_meta()

    async def set_restore_guard(self, *, now: datetime) -> None:
        meta = self._require_meta()
        self._state.meta = replace(meta, restore_guard_at=now)

    async def clear_restore_guard(self) -> None:
        meta = self._require_meta()
        self._state.meta = replace(meta, restore_guard_at=None)

    async def append_audit(self, audit: AuthAuditRecord) -> None:
        self._state.audits.append(audit)

    async def append_revocation(
        self,
        *,
        entity_type: str,
        entity_id: UUID,
        reason: str,
        actor: str,
        trace_id: UUID,
        now: datetime,
    ) -> int:
        meta = self._require_meta()
        revocation_id = self._state.next_revocation_id
        self._state.next_revocation_id += 1
        self._state.revocations.append(
            RevocationRecord(
                id=revocation_id,
                entity_type=entity_type,
                entity_id=entity_id,
                revoked_at=now,
                reason=reason,
                actor=actor,
                trace_id=trace_id,
            )
        )
        self._state.meta = replace(
            meta,
            revocation_high_water=max(meta.revocation_high_water, revocation_id),
        )
        return revocation_id

    async def get_revocation_high_water(self) -> int:
        return self._require_meta().revocation_high_water

    async def list_revocations(
        self, *, after_id: int = 0, limit: int = 100
    ) -> list[RevocationRecord]:
        if limit <= 0:
            return []
        matching = [item for item in self._state.revocations if item.id > after_id]
        matching.sort(key=lambda item: item.id)
        return matching[:limit]

    async def insert_device(self, device: NewDevice) -> None:
        _validate_new_device(device)
        if self._state.owner is None or self._state.owner.id != device.owner_id:
            raise AuthUnavailable
        if device.id in self._state.devices:
            raise AuthUnavailable
        self._state.devices[device.id] = DeviceRecord(
            id=device.id,
            owner_id=device.owner_id,
            name=device.name,
            client_type=device.client_type,
            assurance_level=device.assurance_level,
            trust_state=device.trust_state,
            trust_established_at=device.trust_established_at,
            trust_expires_at=device.trust_expires_at,
            created_at=device.created_at,
            last_seen_at=None,
            last_proof_at=None,
            capabilities=dict(device.capabilities),
            revoked_at=None,
            revoked_reason=None,
            version=1,
        )

    async def get_device(self, device_id: UUID) -> DeviceRecord | None:
        return self._state.devices.get(device_id)

    async def lock_device(self, device_id: UUID) -> DeviceRecord | None:
        return self._state.devices.get(device_id)

    async def list_devices(self, owner_id: UUID) -> list[DeviceRecord]:
        matching = [
            item for item in self._state.devices.values() if item.owner_id == owner_id
        ]
        matching.sort(key=lambda item: (item.created_at, str(item.id)))
        return matching

    async def update_device_trust(
        self,
        device_id: UUID,
        *,
        trust_state: str,
        assurance_level: int,
        trust_established_at: datetime | None,
        trust_expires_at: datetime | None,
        now: datetime,
        expected_version: int,
    ) -> bool:
        del now
        predecessors = _TRUST_TARGET_PREDECESSORS.get(trust_state)
        if predecessors is None:
            return False
        _validate_trust_values(
            assurance_level=assurance_level,
            trust_established_at=trust_established_at,
            trust_expires_at=trust_expires_at,
        )
        current = self._state.devices.get(device_id)
        if current is None:
            return False
        if current.version != expected_version:
            return False
        if current.trust_state not in predecessors:
            return False
        self._state.devices[device_id] = replace(
            current,
            trust_state=trust_state,
            assurance_level=assurance_level,
            trust_established_at=trust_established_at,
            trust_expires_at=trust_expires_at,
            version=current.version + 1,
        )
        return True

    async def rename_device(self, device_id: UUID, *, name: str, now: datetime) -> bool:
        del now
        if not 1 <= len(name) <= 120:
            raise AuthUnavailable
        current = self._state.devices.get(device_id)
        if current is None or current.trust_state == "revoked":
            return False
        self._state.devices[device_id] = replace(
            current, name=name, version=current.version + 1
        )
        return True

    async def _record_device_timestamp(
        self,
        attribute: str,
        device_id: UUID,
        *,
        now: datetime,
        min_interval_seconds: int,
    ) -> bool:
        current = self._state.devices.get(device_id)
        if current is None or current.trust_state == "revoked":
            return False
        cutoff = now - timedelta(seconds=min_interval_seconds)
        previous: datetime | None = getattr(current, attribute)
        if previous is not None and previous > cutoff:
            return False
        self._state.devices[device_id] = replace(current, **{attribute: now})
        return True

    async def record_device_seen(
        self, device_id: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool:
        return await self._record_device_timestamp(
            "last_seen_at",
            device_id,
            now=now,
            min_interval_seconds=min_interval_seconds,
        )

    async def record_device_proof(
        self, device_id: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool:
        return await self._record_device_timestamp(
            "last_proof_at",
            device_id,
            now=now,
            min_interval_seconds=min_interval_seconds,
        )

    async def mark_device_revoked(
        self, device_id: UUID, *, reason: str, now: datetime
    ) -> bool:
        current = self._state.devices.get(device_id)
        if (
            current is None
            or current.trust_state == "revoked"
            or current.revoked_at is not None
        ):
            return False
        self._state.devices[device_id] = replace(
            current,
            trust_state="revoked",
            revoked_at=now,
            revoked_reason=reason,
            version=current.version + 1,
        )
        return True

    async def insert_device_key(self, key: NewDeviceKey) -> bool:
        _validate_new_device_key(key)
        if key.device_id not in self._state.devices:
            raise AuthUnavailable
        if any(
            existing.key_id == key.key_id
            for existing in self._state.device_keys.values()
        ):
            return False
        if key.id in self._state.device_keys:
            raise AuthUnavailable
        self._state.device_keys[key.id] = DeviceKeyRecord(
            id=key.id,
            device_id=key.device_id,
            key_id=key.key_id,
            public_key_jwk=dict(key.public_key_jwk),
            algorithm=key.algorithm,
            protection=key.protection,
            created_at=key.created_at,
            last_used_at=None,
            expires_at=key.expires_at,
            rotated_from_key_id=key.rotated_from_key_id,
            retired_at=None,
            revoked_at=None,
            revoked_reason=None,
        )
        return True

    async def get_device_key_by_key_id(self, key_id: str) -> DeviceKeyRecord | None:
        for existing in self._state.device_keys.values():
            if existing.key_id == key_id:
                return existing
        return None

    async def lock_device_key(self, key_pk: UUID) -> DeviceKeyRecord | None:
        return self._state.device_keys.get(key_pk)

    async def list_device_keys(
        self, device_id: UUID, *, active_only: bool = False
    ) -> list[DeviceKeyRecord]:
        matching = [
            item
            for item in self._state.device_keys.values()
            if item.device_id == device_id
            and (
                not active_only or (item.revoked_at is None and item.retired_at is None)
            )
        ]
        matching.sort(key=lambda item: (item.created_at, str(item.id)))
        return matching

    async def record_device_key_use(
        self, key_pk: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool:
        current = self._state.device_keys.get(key_pk)
        if current is None or current.revoked_at is not None:
            return False
        if current.expires_at is not None and current.expires_at <= now:
            return False
        cutoff = now - timedelta(seconds=min_interval_seconds)
        if current.last_used_at is not None and current.last_used_at > cutoff:
            return False
        self._state.device_keys[key_pk] = replace(current, last_used_at=now)
        return True

    async def rotate_device_key(
        self,
        *,
        old_key_pk: UUID,
        new_key: NewDeviceKey,
        now: datetime,
        grace_expires_at: datetime,
    ) -> bool:
        _validate_new_device_key(new_key)
        old_key = self._state.device_keys.get(old_key_pk)
        if old_key is None:
            return False
        device = self._state.devices.get(old_key.device_id)
        if (
            device is None
            or device.trust_state == "revoked"
            or device.revoked_at is not None
        ):
            return False
        if (
            old_key.device_id != device.id
            or old_key.revoked_at is not None
            or old_key.retired_at is not None
        ):
            return False
        if new_key.device_id != device.id:
            return False
        if any(
            existing.key_id == new_key.key_id
            for existing in self._state.device_keys.values()
        ):
            return False
        if new_key.id in self._state.device_keys:
            raise AuthUnavailable
        self._state.device_keys[new_key.id] = DeviceKeyRecord(
            id=new_key.id,
            device_id=new_key.device_id,
            key_id=new_key.key_id,
            public_key_jwk=dict(new_key.public_key_jwk),
            algorithm=new_key.algorithm,
            protection=new_key.protection,
            created_at=new_key.created_at,
            last_used_at=None,
            expires_at=new_key.expires_at,
            rotated_from_key_id=old_key_pk,
            retired_at=None,
            revoked_at=None,
            revoked_reason=None,
        )
        effective_expiry = (
            grace_expires_at
            if old_key.expires_at is None
            else min(old_key.expires_at, grace_expires_at)
        )
        self._state.device_keys[old_key_pk] = replace(
            old_key,
            retired_at=now,
            expires_at=effective_expiry,
        )
        return True

    async def revoke_device_key(
        self, key_pk: UUID, *, reason: str, now: datetime
    ) -> bool:
        current = self._state.device_keys.get(key_pk)
        if current is None or current.revoked_at is not None:
            return False
        self._state.device_keys[key_pk] = replace(
            current, revoked_at=now, revoked_reason=reason
        )
        return True

    async def revoke_device_keys(
        self, device_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]:
        revoked: list[UUID] = []
        matching = [
            item
            for item in self._state.device_keys.values()
            if item.device_id == device_id and item.revoked_at is None
        ]
        matching.sort(key=lambda item: (item.created_at, str(item.id)))
        for current in matching:
            self._state.device_keys[current.id] = replace(
                current, revoked_at=now, revoked_reason=reason
            )
            revoked.append(current.id)
        return revoked


class MemoryDeviceRevocationStore:
    """Transactional in-memory adapter; failed transactions roll back."""

    def __init__(self, *, seed_meta: bool = True) -> None:
        state = _MemoryState()
        if not seed_meta:
            state.meta = None
        self._state = state
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[MemoryDeviceRevocationOps]:
        async with self._lock:
            working = deepcopy(self._state)
            ops = MemoryDeviceRevocationOps(_state=working)
            yield ops
            self._state = working
