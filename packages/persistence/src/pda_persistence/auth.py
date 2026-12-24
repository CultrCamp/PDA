"""Versioned authentication aggregate; all mutations have one database writer.

The small single-owner aggregate is validated on every read. Audit events are
separate append-only records, and contain neither credential material nor tokens.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from pda_persistence.db import session_scope
from pda_persistence.schema import auth_audit, auth_state, owner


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
    def __init__(self, session_factory) -> None:
        self._sessions = session_factory

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[AuthTransaction]:
        try:
            async with session_scope(self._sessions) as session, session.begin():
                state = await session.scalar(
                    select(auth_state.c.state)
                    .where(auth_state.c.singleton.is_(True))
                    .with_for_update()
                )
                if state is None:
                    raise AuthUnavailable
                tx = AuthTransaction(state=AuthState.model_validate(state))
                yield tx
                # Owner singleton and auth state commit in the same transaction.
                if tx.state.owner_id is not None:
                    await session.execute(
                        insert(owner)
                        .values(id=tx.state.owner_id)
                        .on_conflict_do_nothing(index_elements=["id"])
                    )
                await session.execute(
                    update(auth_state)
                    .where(auth_state.c.singleton.is_(True))
                    .values(state=tx.state.model_dump(mode="json"))
                )
                for event in tx.audit:
                    await session.execute(
                        auth_audit.insert().values(
                            event=event.event,
                            outcome=event.outcome,
                            trace_id=event.trace_id,
                            occurred_at=datetime.fromtimestamp(event.at, tz=UTC),
                            actor_id=event.actor_id,
                            session_id=event.session_id,
                            target_id=event.target_id,
                            status_code=event.status_code,
                            error_code=event.error_code,
                        )
                    )
        except (SQLAlchemyError, OSError, TimeoutError, ValidationError) as exc:
            raise AuthUnavailable from exc
