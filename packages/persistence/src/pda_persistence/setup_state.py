"""Setup completion state store (ADR-026)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Protocol

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_persistence.db import session_scope
from pda_persistence.schema import settings


class SetupStateUnavailable(RuntimeError):
    """Setup completion state cannot be read or written."""


class SetupStateStore(Protocol):
    async def is_completed(self) -> bool: ...

    async def mark_completed(self) -> None: ...


class InMemorySetupStateStore:
    def __init__(self) -> None:
        self.completed = False

    async def is_completed(self) -> bool:
        return self.completed

    async def mark_completed(self) -> None:
        self.completed = True


class PostgresSetupStateStore:
    """Persist setup completion in the single-owner ``settings`` table."""

    SCOPE = "setup"
    KEY = "state"

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    async def is_completed(self) -> bool:
        try:
            async with session_scope(self._sessions) as session:
                raw = (
                    await session.execute(
                        select(settings.c.value).where(
                            settings.c.scope == self.SCOPE,
                            settings.c.key == self.KEY,
                        )
                    )
                ).scalar_one_or_none()
        except SQLAlchemyError, OSError, TimeoutError, ValueError:
            raise SetupStateUnavailable from None
        if raw is None:
            return False
        payload = json.loads(raw) if isinstance(raw, str) else raw
        return isinstance(payload, dict) and payload.get("completed") is True

    async def mark_completed(self) -> None:
        now = datetime.now(UTC)
        payload = {"completed": True, "completed_at": now.isoformat()}
        try:
            async with session_scope(self._sessions) as session, session.begin():
                row = (
                    await session.execute(
                        select(settings.c.version)
                        .where(
                            settings.c.scope == self.SCOPE,
                            settings.c.key == self.KEY,
                        )
                        .with_for_update()
                    )
                ).first()
                if row is None:
                    await session.execute(
                        settings.insert().values(
                            scope=self.SCOPE,
                            key=self.KEY,
                            value=payload,
                            schema_version=1,
                            version=1,
                            updated_at=now,
                        )
                    )
                else:
                    await session.execute(
                        update(settings)
                        .where(
                            settings.c.scope == self.SCOPE,
                            settings.c.key == self.KEY,
                        )
                        .values(
                            value=payload,
                            version=int(row[0]) + 1,
                            updated_at=now,
                        )
                    )
        except SQLAlchemyError, OSError, TimeoutError, ValueError:
            raise SetupStateUnavailable from None
