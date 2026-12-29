"""Owner-selected original text retention policy and deletion scope reporting."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_persistence.db import session_scope
from pda_persistence.schema import retention_policy

DEFAULT_RETENTION_DAYS = 30
MAX_RETENTION_DAYS = 3650

CONTROLLABLE_DELETION_SCOPE: tuple[str, ...] = (
    "conversation_messages",
    "memory_revisions",
    "memory_links",
    "outbox",
)
EXTERNAL_RETENTION_NOTE = (
    "외부 AI Provider로 전송된 요청·응답은 Provider의 보존·삭제 정책을 따르며, "
    "서버가 Provider 측 사본의 즉시 삭제를 보장하지 않습니다. "
    "전송은 현재 대화 맥락과 설정된 기억 범위로 최소화합니다."
)
BACKUP_DELAY_NOTE = (
    "삭제 tombstone은 백업 복원 후 다시 적용되지만, 이미 생성된 백업 사본의 물리적 "
    "삭제는 백업 주기와 보존 기간에 따라 지연됩니다."
)


class RetentionPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    owner_id: UUID
    retention_days: int = Field(ge=1, le=MAX_RETENTION_DAYS)
    archive_days: int | None = Field(default=None, ge=1, le=MAX_RETENTION_DAYS)
    version: int = Field(default=0, ge=0)
    updated_at: datetime | None = None


class RetentionConflict(Exception):
    """The retention policy version conflicts with stored state."""


class RetentionUnavailable(Exception):
    """Retention persistence is unavailable."""


class RetentionStore(Protocol):
    async def get(self, owner_id: UUID) -> RetentionPolicy: ...

    async def set(
        self,
        owner_id: UUID,
        *,
        retention_days: int,
        archive_days: int | None,
        expected_version: int,
        now: datetime,
    ) -> RetentionPolicy: ...


@runtime_checkable
class RecalculatingRetentionStore(Protocol):
    async def set_and_recalculate(
        self,
        owner_id: UUID,
        *,
        retention_days: int,
        archive_days: int | None,
        expected_version: int,
        now: datetime,
        recalculate: Callable[[RetentionPolicy], Awaitable[object]] | None = None,
    ) -> RetentionPolicy: ...


def default_policy(owner_id: UUID) -> RetentionPolicy:
    return RetentionPolicy(
        owner_id=owner_id,
        retention_days=DEFAULT_RETENTION_DAYS,
        archive_days=None,
        version=0,
        updated_at=None,
    )


class InMemoryRetentionStore:
    """Process-local retention store for unit tests and the loopback API."""

    def __init__(self) -> None:
        self._policies: dict[UUID, RetentionPolicy] = {}
        self._lock = asyncio.Lock()

    async def get(self, owner_id: UUID) -> RetentionPolicy:
        return self._policies.get(owner_id, default_policy(owner_id))

    async def set(
        self,
        owner_id: UUID,
        *,
        retention_days: int,
        archive_days: int | None,
        expected_version: int,
        now: datetime,
    ) -> RetentionPolicy:
        return await self.set_and_recalculate(
            owner_id,
            retention_days=retention_days,
            archive_days=archive_days,
            expected_version=expected_version,
            now=now,
        )

    async def set_and_recalculate(
        self,
        owner_id: UUID,
        *,
        retention_days: int,
        archive_days: int | None,
        expected_version: int,
        now: datetime,
        recalculate: Callable[[RetentionPolicy], Awaitable[object]] | None = None,
    ) -> RetentionPolicy:
        """Persist the policy only after recalculation succeeds under the lock."""
        async with self._lock:
            current = self._policies.get(owner_id, default_policy(owner_id))
            if current.version != expected_version:
                raise RetentionConflict("retention_version_conflict")
            updated = RetentionPolicy(
                owner_id=owner_id,
                retention_days=retention_days,
                archive_days=archive_days,
                version=current.version + 1,
                updated_at=now,
            )
            if recalculate is not None:
                await recalculate(updated)
            self._policies[owner_id] = updated
            return updated


class PostgresRetentionStore:
    recalculates_expiry = True

    def __init__(self, session_factory) -> None:
        self._sessions = session_factory

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with session_scope(self._sessions) as session:
                yield session
        except SQLAlchemyError, OSError, TimeoutError, ValueError:
            raise RetentionUnavailable from None

    async def get(self, owner_id: UUID) -> RetentionPolicy:
        async with self._connection() as session:
            row = (
                (
                    await session.execute(
                        select(
                            retention_policy.c.owner_id,
                            retention_policy.c.retention_days,
                            retention_policy.c.archive_days,
                            retention_policy.c.version,
                            retention_policy.c.updated_at,
                        ).where(retention_policy.c.owner_id == owner_id)
                    )
                )
                .mappings()
                .first()
            )
        if row is None:
            return default_policy(owner_id)
        return RetentionPolicy(
            owner_id=row["owner_id"],
            retention_days=int(row["retention_days"]),
            archive_days=row["archive_days"],
            version=int(row["version"]),
            updated_at=row["updated_at"],
        )

    async def set(
        self,
        owner_id: UUID,
        *,
        retention_days: int,
        archive_days: int | None,
        expected_version: int,
        now: datetime,
    ) -> RetentionPolicy:
        return await self.set_and_recalculate(
            owner_id,
            retention_days=retention_days,
            archive_days=archive_days,
            expected_version=expected_version,
            now=now,
        )

    async def set_and_recalculate(
        self,
        owner_id: UUID,
        *,
        retention_days: int,
        archive_days: int | None,
        expected_version: int,
        now: datetime,
    ) -> RetentionPolicy:
        """Persist the policy and recalculate expiry in one transaction."""
        async with self._connection() as session, session.begin():
            row = (
                await session.execute(
                    select(retention_policy.c.version)
                    .where(retention_policy.c.owner_id == owner_id)
                    .with_for_update()
                )
            ).first()
            current_version = 0 if row is None else int(row[0])
            if current_version != expected_version:
                raise RetentionConflict("retention_version_conflict")
            next_version = current_version + 1
            if row is None:
                await session.execute(
                    retention_policy.insert().values(
                        id=uuid4(),
                        owner_id=owner_id,
                        retention_days=retention_days,
                        archive_days=archive_days,
                        version=next_version,
                        updated_at=now,
                    )
                )
            else:
                await session.execute(
                    update(retention_policy)
                    .where(retention_policy.c.owner_id == owner_id)
                    .values(
                        retention_days=retention_days,
                        archive_days=archive_days,
                        version=next_version,
                        updated_at=now,
                    )
                )
            from pda_persistence.postgres import recalculate_expiry_in_session

            await recalculate_expiry_in_session(session, owner_id, retention_days)
        return RetentionPolicy(
            owner_id=owner_id,
            retention_days=retention_days,
            archive_days=archive_days,
            version=next_version,
            updated_at=now,
        )


class RetentionService:
    """Applies retention policy updates and keeps expiry recalculation consistent."""

    def __init__(self, store: RetentionStore, repository: object | None = None) -> None:
        self._store = store
        self._repository = repository

    async def get_policy(self, owner_id: UUID) -> RetentionPolicy:
        return await self._store.get(owner_id)

    async def update_policy(
        self,
        owner_id: UUID,
        *,
        retention_days: int,
        archive_days: int | None,
        expected_version: int,
        now: datetime | None = None,
    ) -> RetentionPolicy:
        timestamp = now if now is not None else datetime.now(UTC)
        recalculate = getattr(self._repository, "recalculate_expiry", None)
        if getattr(self._store, "recalculates_expiry", False) or not callable(
            recalculate
        ):
            return await self._store.set(
                owner_id,
                retention_days=retention_days,
                archive_days=archive_days,
                expected_version=expected_version,
                now=timestamp,
            )
        if isinstance(self._store, RecalculatingRetentionStore):
            return await self._store.set_and_recalculate(
                owner_id,
                retention_days=retention_days,
                archive_days=archive_days,
                expected_version=expected_version,
                now=timestamp,
                recalculate=lambda policy: recalculate(
                    owner_id, policy.retention_days, timestamp
                ),
            )
        policy = await self._store.set(
            owner_id,
            retention_days=retention_days,
            archive_days=archive_days,
            expected_version=expected_version,
            now=timestamp,
        )
        await recalculate(owner_id, policy.retention_days, timestamp)
        return policy
