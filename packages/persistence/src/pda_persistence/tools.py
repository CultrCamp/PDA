"""Durable tool claim and idempotent execution."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from copy import deepcopy
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_persistence.db import session_scope
from pda_persistence.schema import tool_audit, tool_call
from pda_security.tools import (
    ToolAudit,
    ToolCall,
    ToolError,
    ToolTransaction,
    ToolUnavailable,
)


class MemoryToolStore:
    """Synthetic effect-boundary adapter; never a production fallback."""

    def __init__(self) -> None:
        self.calls: dict[UUID, ToolCall] = {}
        self.audit: list[ToolAudit] = []
        self.available = True
        self._lock = asyncio.Lock()

    def check(self) -> None:
        if not self.available:
            raise ToolUnavailable

    async def create(self, call: ToolCall, audit: ToolAudit) -> ToolCall:
        self.check()
        async with self._lock:
            for existing in self.calls.values():
                if (existing.principal.owner_id, existing.idempotency_key) == (
                    call.principal.owner_id,
                    call.idempotency_key,
                ):
                    if existing.request_hash != call.request_hash:
                        raise ToolError("idempotency_conflict", 409)
                    return deepcopy(existing)
            self.calls[call.id] = deepcopy(call)
            self.audit.append(audit)
            return deepcopy(call)

    @asynccontextmanager
    async def transaction(
        self, call_id: UUID, owner_id: UUID
    ) -> AsyncGenerator[ToolTransaction]:
        self.check()
        async with self._lock:
            call = self.calls.get(call_id)
            if call is None or call.principal.owner_id != owner_id:
                raise ToolError("tool_call_missing", 404)
            tx = ToolTransaction(call=deepcopy(call))
            yield tx
            self.calls[call_id] = tx.call
            self.audit.extend(tx.audit)

    async def record(self, audit: ToolAudit) -> None:
        self.check()
        async with self._lock:
            self.audit.append(audit)


async def append_audit(session: AsyncSession, audit: ToolAudit) -> None:
    await session.execute(
        tool_audit.insert().values(
            event_id=audit.event_id,
            call_id=audit.call_id,
            owner_id=audit.owner_id,
            event=audit.event,
            record=audit.model_dump(mode="json"),
        )
    )


class PostgresToolStore:
    def __init__(self, session_factory) -> None:
        self._sessions = session_factory

    @asynccontextmanager
    async def connection(self) -> AsyncGenerator[AsyncSession]:
        try:
            async with session_scope(self._sessions) as session, session.begin():
                yield session
        except (SQLAlchemyError, OSError, TimeoutError, ValidationError) as exc:
            raise ToolUnavailable from exc

    async def create(self, call: ToolCall, audit: ToolAudit) -> ToolCall:
        async with self.connection() as session:
            statement = (
                insert(tool_call)
                .values(
                    id=call.id,
                    owner_id=call.principal.owner_id,
                    idempotency_key=call.idempotency_key,
                    state=call.model_dump(mode="json"),
                )
                .on_conflict_do_nothing(index_elements=["owner_id", "idempotency_key"])
                .returning(tool_call.c.id)
            )
            inserted = await session.scalar(statement)
            state = await session.scalar(
                select(tool_call.c.state).where(
                    tool_call.c.owner_id == call.principal.owner_id,
                    tool_call.c.idempotency_key == call.idempotency_key,
                )
            )
            stored = ToolCall.model_validate(state)
            if stored.request_hash != call.request_hash:
                raise ToolError("idempotency_conflict", 409)
            if inserted:
                await append_audit(session, audit)
            return stored

    @asynccontextmanager
    async def transaction(
        self, call_id: UUID, owner_id: UUID
    ) -> AsyncGenerator[ToolTransaction]:
        async with self.connection() as session:
            value = await session.scalar(
                select(tool_call.c.state)
                .where(tool_call.c.id == call_id, tool_call.c.owner_id == owner_id)
                .with_for_update()
            )
            if value is None:
                raise ToolError("tool_call_missing", 404)
            tx = ToolTransaction(call=ToolCall.model_validate(value))
            yield tx
            await session.execute(
                update(tool_call)
                .where(tool_call.c.id == call_id)
                .values(state=tx.call.model_dump(mode="json"))
            )
            for audit in tx.audit:
                await append_audit(session, audit)

    async def record(self, audit: ToolAudit) -> None:
        async with self.connection() as session:
            await append_audit(session, audit)
