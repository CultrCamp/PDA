"""Durable tool claim and one-use approval consumption."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from copy import deepcopy
from uuid import UUID

import asyncpg
from pydantic import ValidationError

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


async def append_audit(connection: asyncpg.Connection, audit: ToolAudit) -> None:
    await connection.execute(
        "INSERT INTO tool_audit(event_id,call_id,owner_id,event,record) VALUES($1,$2,$3,$4,$5::jsonb)",
        audit.event_id,
        audit.call_id,
        audit.owner_id,
        audit.event,
        audit.model_dump_json(),
    )


class PostgresToolStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    @asynccontextmanager
    async def connection(self) -> AsyncGenerator[asyncpg.Connection]:
        try:
            async with (
                self.pool.acquire(timeout=3) as connection,
                connection.transaction(),
            ):
                yield connection
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
            ValidationError,
        ) as exc:
            raise ToolUnavailable from exc

    async def create(self, call: ToolCall, audit: ToolAudit) -> ToolCall:
        async with self.connection() as connection:
            inserted = await connection.fetchval(
                "INSERT INTO tool_call(id,owner_id,idempotency_key,state) VALUES($1,$2,$3,$4::jsonb) "
                "ON CONFLICT(owner_id,idempotency_key) DO NOTHING RETURNING id",
                call.id,
                call.principal.owner_id,
                call.idempotency_key,
                call.model_dump_json(),
            )
            stored = ToolCall.model_validate_json(
                await connection.fetchval(
                    "SELECT state FROM tool_call WHERE owner_id=$1 AND idempotency_key=$2",
                    call.principal.owner_id,
                    call.idempotency_key,
                )
            )
            if stored.request_hash != call.request_hash:
                raise ToolError("idempotency_conflict", 409)
            if inserted:
                await append_audit(connection, audit)
            return stored

    @asynccontextmanager
    async def transaction(
        self, call_id: UUID, owner_id: UUID
    ) -> AsyncGenerator[ToolTransaction]:
        async with self.connection() as connection:
            value = await connection.fetchval(
                "SELECT state FROM tool_call WHERE id=$1 AND owner_id=$2 FOR UPDATE",
                call_id,
                owner_id,
            )
            if value is None:
                raise ToolError("tool_call_missing", 404)
            tx = ToolTransaction(call=ToolCall.model_validate_json(value))
            yield tx
            await connection.execute(
                "UPDATE tool_call SET state=$1::jsonb WHERE id=$2",
                tx.call.model_dump_json(),
                call_id,
            )
            for audit in tx.audit:
                await append_audit(connection, audit)

    async def record(self, audit: ToolAudit) -> None:
        async with self.connection() as connection:
            await append_audit(connection, audit)
