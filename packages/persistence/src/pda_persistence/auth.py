"""Versioned authentication aggregate; all mutations have one database writer.

The small single-owner aggregate is validated on every read. Audit events are
separate append-only records, and contain neither credential material nor tokens.
"""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from copy import deepcopy
from typing import Literal, Protocol
from uuid import UUID, uuid4

import asyncpg
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credential(Record):
    id: str
    data: str
    counter: int = 0
    flags: int
    label: str
    revoked: bool = False


class Session(Record):
    id: UUID
    secret_hash: str
    csrf_hash: str
    credential_id: str | None
    issued: float
    seen: float
    expires: float
    verified: float
    revoked: bool = False
    recovery: bool = False


class Challenge(Record):
    purpose: Literal["setup", "login", "register", "reauth"]
    state: dict
    expires: float
    binding: str


class Recovery(Record):
    salt: str
    digest: str
    expires: float
    used: bool = False


class AuthState(Record):
    schema_version: Literal[1] = 1
    owner_id: UUID | None = None
    pending_owner_id: UUID = Field(default_factory=uuid4)
    setup_hash: str | None = None
    setup_expires: float = 0
    credentials: dict[str, Credential] = Field(default_factory=dict)
    sessions: dict[str, Session] = Field(default_factory=dict)
    challenges: dict[str, Challenge] = Field(default_factory=dict)
    recovery: list[Recovery] = Field(default_factory=list)
    attempts: dict[str, list[float]] = Field(default_factory=dict)


class Audit(Record):
    event: str
    outcome: Literal["ok", "denied"]
    trace_id: UUID
    at: float
    actor_id: UUID | None = None
    session_id: UUID | None = None
    target_id: str | None = None
    status_code: int = 200
    error_code: str | None = None


class AuthUnavailable(RuntimeError):
    pass


class AuthTransaction(Record):
    state: AuthState
    audit: list[Audit] = Field(default_factory=list)


class AuthStore(Protocol):
    def transaction(self): ...


class MemoryAuthStore:
    """Synthetic test adapter, never selected by the application entrypoint."""

    def __init__(self) -> None:
        self.state = AuthState()
        self.audit: list[Audit] = []
        self.available = True
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[AuthTransaction]:
        if not self.available:
            raise AuthUnavailable
        async with self._lock:
            tx = AuthTransaction(state=deepcopy(self.state))
            yield tx
            self.state = tx.state
            self.audit.extend(tx.audit)


class PostgresAuthStore:
    def __init__(self, pool: asyncpg.Pool) -> None:
        self.pool = pool

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[AuthTransaction]:
        try:
            async with (
                self.pool.acquire(timeout=3) as connection,
                connection.transaction(),
            ):
                row = await connection.fetchrow(
                    "SELECT state FROM auth_state WHERE singleton FOR UPDATE"
                )
                if row is None:
                    raise AuthUnavailable
                tx = AuthTransaction(state=AuthState.model_validate_json(row["state"]))
                yield tx
                # Owner singleton and auth state commit in the same transaction.
                if tx.state.owner_id is not None:
                    await connection.execute(
                        "INSERT INTO owner(id) VALUES($1) ON CONFLICT(id) DO NOTHING",
                        tx.state.owner_id,
                    )
                await connection.execute(
                    "UPDATE auth_state SET state=$1::jsonb WHERE singleton",
                    tx.state.model_dump_json(),
                )
                for event in tx.audit:
                    await connection.execute(
                        "INSERT INTO auth_audit(event,outcome,trace_id,occurred_at,"
                        "actor_id,session_id,target_id,status_code,error_code) "
                        "VALUES($1,$2,$3,to_timestamp($4),$5,$6,$7,$8,$9)",
                        event.event,
                        event.outcome,
                        event.trace_id,
                        event.at,
                        event.actor_id,
                        event.session_id,
                        event.target_id,
                        event.status_code,
                        event.error_code,
                    )
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
            ValidationError,
        ) as exc:
            raise AuthUnavailable from exc
