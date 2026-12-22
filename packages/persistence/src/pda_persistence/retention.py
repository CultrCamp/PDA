"""Owner-selected original text retention policy and deletion scope reporting."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID, uuid4

import asyncpg
from pydantic import BaseModel, ConfigDict, Field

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
            self._policies[owner_id] = updated
            return updated


class PostgresRetentionStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self._pool = pool

    @asynccontextmanager
    async def _connection(self) -> AsyncGenerator[asyncpg.Connection]:
        try:
            async with self._pool.acquire(timeout=3) as connection:
                yield connection
        except (asyncpg.PostgresError, OSError, TimeoutError, ValueError):
            raise RetentionUnavailable from None

    async def get(self, owner_id: UUID) -> RetentionPolicy:
        async with self._connection() as connection:
            row = await connection.fetchrow(
                """SELECT owner_id, retention_days, archive_days, version, updated_at
                   FROM retention_policy WHERE owner_id=$1""",
                owner_id,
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
        async with self._connection() as connection, connection.transaction():
            row = await connection.fetchrow(
                """SELECT version FROM retention_policy
                   WHERE owner_id=$1 FOR UPDATE""",
                owner_id,
            )
            current_version = 0 if row is None else int(row["version"])
            if current_version != expected_version:
                raise RetentionConflict("retention_version_conflict")
            next_version = current_version + 1
            if row is None:
                await connection.execute(
                    """INSERT INTO retention_policy
                           (id, owner_id, retention_days, archive_days, version, updated_at)
                       VALUES ($1, $2, $3, $4, $5, $6)""",
                    uuid4(),
                    owner_id,
                    retention_days,
                    archive_days,
                    next_version,
                    now,
                )
            else:
                await connection.execute(
                    """UPDATE retention_policy
                       SET retention_days=$2, archive_days=$3, version=$4, updated_at=$5
                       WHERE owner_id=$1""",
                    owner_id,
                    retention_days,
                    archive_days,
                    next_version,
                    now,
                )
        return RetentionPolicy(
            owner_id=owner_id,
            retention_days=retention_days,
            archive_days=archive_days,
            version=next_version,
            updated_at=now,
        )


def policy_now() -> datetime:
    return datetime.now(UTC)
