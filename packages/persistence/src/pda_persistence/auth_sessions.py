"""Normalized authentication session and token-family operations (ADR-036).

A session owns a token family: one current token and optional retired tokens
that remain usable for authentication only during a short grace window. Every
operation takes the caller's UTC ``now`` so expiry and throttling are
deterministic and never depend on the host clock.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Callable, Mapping
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol
from uuid import UUID

from sqlalchemy import and_, delete, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.sql.elements import ColumnElement

from pda_persistence.auth import AuthUnavailable
from pda_persistence.db import affected_rows, session_scope
from pda_persistence.schema import auth_session, session_token

AuthMethod = Literal["passkey", "oidc", "device_renewal", "recovery"]


@dataclass(frozen=True, slots=True)
class NewSession:
    id: UUID
    owner_id: UUID
    auth_method: AuthMethod
    issued_at: datetime
    last_activity_at: datetime
    absolute_expires_at: datetime
    device_id: UUID | None = None
    initial_credential_id: UUID | None = None
    binding_level: int = 0
    last_proof_at: datetime | None = None
    last_verified_at: datetime | None = None
    recovery: bool = False
    version: int = 1


@dataclass(frozen=True, slots=True)
class NewSessionToken:
    id: UUID
    token_hash: str
    csrf_hash: str
    issued_at: datetime


@dataclass(frozen=True, slots=True)
class SessionRecord:
    id: UUID
    owner_id: UUID
    device_id: UUID | None
    initial_credential_id: UUID | None
    auth_method: str
    binding_level: int
    issued_at: datetime
    last_activity_at: datetime
    last_proof_at: datetime | None
    last_verified_at: datetime | None
    absolute_expires_at: datetime
    revoked_at: datetime | None
    revoked_reason: str | None
    recovery: bool
    version: int


@dataclass(frozen=True, slots=True)
class TokenSessionView:
    token_id: UUID
    session_id: UUID
    csrf_hash: str
    token_issued_at: datetime
    retired_at: datetime | None
    grace_expires_at: datetime | None
    token_revoked_at: datetime | None
    owner_id: UUID
    device_id: UUID | None
    initial_credential_id: UUID | None
    auth_method: str
    binding_level: int
    issued_at: datetime
    last_activity_at: datetime
    last_proof_at: datetime | None
    last_verified_at: datetime | None
    absolute_expires_at: datetime
    revoked_at: datetime | None
    revoked_reason: str | None
    recovery: bool
    version: int


class SessionTokenOperations(Protocol):
    async def create_session(
        self, *, session: NewSession, token: NewSessionToken
    ) -> None: ...

    async def find_token(self, token_hash: str) -> TokenSessionView | None: ...

    async def lock_session(self, session_id: UUID) -> SessionRecord | None: ...

    async def rotate_token(
        self,
        *,
        session_id: UUID,
        old_token_hash: str,
        new: NewSessionToken,
        now: datetime,
        grace_expires_at: datetime,
    ) -> bool: ...

    async def mark_verified(
        self, session_id: UUID, *, verified_at: datetime, now: datetime
    ) -> bool: ...

    async def record_activity(
        self, session_id: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool: ...

    async def record_proof(
        self, session_id: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool: ...

    async def revoke_session(
        self, session_id: UUID, *, reason: str, now: datetime
    ) -> bool: ...

    async def revoke_sessions_for_device(
        self, device_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]: ...

    async def revoke_sessions_for_credential(
        self, credential_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]: ...

    async def revoke_all_sessions(
        self, owner_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]: ...

    async def list_sessions(self, owner_id: UUID) -> list[SessionRecord]: ...

    async def prune_expired_sessions(
        self,
        *,
        now: datetime,
        idle_cutoff: datetime | None = None,
        retention_grace_seconds: int = 0,
    ) -> int: ...


def is_token_valid_for_auth(
    view: TokenSessionView, *, now: datetime, idle_seconds: int
) -> tuple[bool, bool]:
    """Return ``(allowed, is_grace)`` for an authentication attempt.

    Grace tokens are accepted only for authentication; callers must reject
    rotation and privilege escalation when ``is_grace`` is true.
    """
    if view.revoked_at is not None or view.token_revoked_at is not None:
        return False, False
    if now >= view.absolute_expires_at:
        return False, False
    if view.last_activity_at + timedelta(seconds=idle_seconds) <= now:
        return False, False
    if (view.retired_at is None) != (view.grace_expires_at is None):
        return False, False
    if view.retired_at is not None:
        assert view.grace_expires_at is not None
        if now >= view.grace_expires_at:
            return False, False
        return True, True
    return True, False


def _session_from_mapping(row: Mapping[str, Any]) -> SessionRecord:
    return SessionRecord(
        id=row["id"],
        owner_id=row["owner_id"],
        device_id=row["device_id"],
        initial_credential_id=row["initial_credential_id"],
        auth_method=row["auth_method"],
        binding_level=row["binding_level"],
        issued_at=row["issued_at"],
        last_activity_at=row["last_activity_at"],
        last_proof_at=row["last_proof_at"],
        last_verified_at=row["last_verified_at"],
        absolute_expires_at=row["absolute_expires_at"],
        revoked_at=row["revoked_at"],
        revoked_reason=row["revoked_reason"],
        recovery=row["recovery"],
        version=row["version"],
    )


def _view_from_mapping(row: Mapping[str, Any]) -> TokenSessionView:
    return TokenSessionView(
        token_id=row["token_id"],
        session_id=row["session_id"],
        csrf_hash=row["csrf_hash"],
        token_issued_at=row["token_issued_at"],
        retired_at=row["retired_at"],
        grace_expires_at=row["grace_expires_at"],
        token_revoked_at=row["token_revoked_at"],
        owner_id=row["owner_id"],
        device_id=row["device_id"],
        initial_credential_id=row["initial_credential_id"],
        auth_method=row["auth_method"],
        binding_level=row["binding_level"],
        issued_at=row["issued_at"],
        last_activity_at=row["last_activity_at"],
        last_proof_at=row["last_proof_at"],
        last_verified_at=row["last_verified_at"],
        absolute_expires_at=row["absolute_expires_at"],
        revoked_at=row["revoked_at"],
        revoked_reason=row["revoked_reason"],
        recovery=row["recovery"],
        version=row["version"],
    )


class PostgresSessionTokenOps:
    """Session/token operations bound to one caller-owned AsyncSession."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create_session(
        self, *, session: NewSession, token: NewSessionToken
    ) -> None:
        try:
            await self._session.execute(
                auth_session.insert().values(
                    id=session.id,
                    owner_id=session.owner_id,
                    device_id=session.device_id,
                    initial_credential_id=session.initial_credential_id,
                    auth_method=session.auth_method,
                    binding_level=session.binding_level,
                    issued_at=session.issued_at,
                    last_activity_at=session.last_activity_at,
                    last_proof_at=session.last_proof_at,
                    last_verified_at=session.last_verified_at,
                    absolute_expires_at=session.absolute_expires_at,
                    recovery=session.recovery,
                    version=session.version,
                )
            )
            await self._session.execute(
                session_token.insert().values(
                    id=token.id,
                    session_id=session.id,
                    token_hash=token.token_hash,
                    csrf_hash=token.csrf_hash,
                    issued_at=token.issued_at,
                )
            )
        except IntegrityError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise AuthUnavailable from exc

    async def find_token(self, token_hash: str) -> TokenSessionView | None:
        statement = (
            select(
                session_token.c.id.label("token_id"),
                session_token.c.session_id,
                session_token.c.csrf_hash,
                session_token.c.issued_at.label("token_issued_at"),
                session_token.c.retired_at,
                session_token.c.grace_expires_at,
                session_token.c.revoked_at.label("token_revoked_at"),
                auth_session.c.owner_id,
                auth_session.c.device_id,
                auth_session.c.initial_credential_id,
                auth_session.c.auth_method,
                auth_session.c.binding_level,
                auth_session.c.issued_at,
                auth_session.c.last_activity_at,
                auth_session.c.last_proof_at,
                auth_session.c.last_verified_at,
                auth_session.c.absolute_expires_at,
                auth_session.c.revoked_at,
                auth_session.c.revoked_reason,
                auth_session.c.recovery,
                auth_session.c.version,
            )
            .select_from(
                session_token.join(
                    auth_session,
                    auth_session.c.id == session_token.c.session_id,
                )
            )
            .where(session_token.c.token_hash == token_hash)
        )
        try:
            row = (await self._session.execute(statement)).mappings().first()
        except IntegrityError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise AuthUnavailable from exc
        return None if row is None else _view_from_mapping(row)

    async def lock_session(self, session_id: UUID) -> SessionRecord | None:
        try:
            row = (
                (
                    await self._session.execute(
                        select(auth_session)
                        .where(auth_session.c.id == session_id)
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
        except IntegrityError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise AuthUnavailable from exc
        return None if row is None else _session_from_mapping(row)

    async def rotate_token(
        self,
        *,
        session_id: UUID,
        old_token_hash: str,
        new: NewSessionToken,
        now: datetime,
        grace_expires_at: datetime,
    ) -> bool:
        if grace_expires_at <= now:
            raise ValueError("grace_expires_at must be after now")
        try:
            session_row = (
                (
                    await self._session.execute(
                        select(auth_session)
                        .where(auth_session.c.id == session_id)
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if session_row is None:
                return False
            record = _session_from_mapping(session_row)
            if record.revoked_at is not None or now >= record.absolute_expires_at:
                return False
            old_row = (
                (
                    await self._session.execute(
                        select(
                            session_token.c.id,
                            session_token.c.revoked_at,
                            session_token.c.retired_at,
                        ).where(
                            session_token.c.token_hash == old_token_hash,
                            session_token.c.session_id == session_id,
                        )
                    )
                )
                .mappings()
                .first()
            )
            if old_row is None:
                return False
            if old_row["revoked_at"] is not None or old_row["retired_at"] is not None:
                return False
            await self._session.execute(
                update(session_token)
                .where(session_token.c.id == old_row["id"])
                .values(retired_at=now, grace_expires_at=grace_expires_at)
            )
            await self._session.execute(
                session_token.insert().values(
                    id=new.id,
                    session_id=session_id,
                    token_hash=new.token_hash,
                    csrf_hash=new.csrf_hash,
                    issued_at=new.issued_at,
                )
            )
            await self._session.execute(
                update(auth_session)
                .where(auth_session.c.id == session_id)
                .values(version=auth_session.c.version + 1)
            )
            return True
        except IntegrityError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise AuthUnavailable from exc

    async def mark_verified(
        self, session_id: UUID, *, verified_at: datetime, now: datetime
    ) -> bool:
        try:
            result = await self._session.execute(
                update(auth_session)
                .where(
                    auth_session.c.id == session_id,
                    auth_session.c.revoked_at.is_(None),
                    auth_session.c.absolute_expires_at > now,
                )
                .values(
                    last_verified_at=verified_at,
                    version=auth_session.c.version + 1,
                )
            )
            return affected_rows(result) == 1
        except IntegrityError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise AuthUnavailable from exc

    async def record_activity(
        self, session_id: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool:
        threshold = now - timedelta(seconds=min_interval_seconds)
        try:
            result = await self._session.execute(
                update(auth_session)
                .where(
                    auth_session.c.id == session_id,
                    auth_session.c.revoked_at.is_(None),
                    auth_session.c.absolute_expires_at > now,
                    auth_session.c.last_activity_at <= threshold,
                )
                .values(last_activity_at=now)
            )
            return affected_rows(result) == 1
        except IntegrityError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise AuthUnavailable from exc

    async def record_proof(
        self, session_id: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool:
        threshold = now - timedelta(seconds=min_interval_seconds)
        try:
            result = await self._session.execute(
                update(auth_session)
                .where(
                    auth_session.c.id == session_id,
                    auth_session.c.revoked_at.is_(None),
                    auth_session.c.absolute_expires_at > now,
                    or_(
                        auth_session.c.last_proof_at.is_(None),
                        auth_session.c.last_proof_at <= threshold,
                    ),
                )
                .values(last_proof_at=now)
            )
            return affected_rows(result) == 1
        except IntegrityError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise AuthUnavailable from exc

    async def revoke_session(
        self, session_id: UUID, *, reason: str, now: datetime
    ) -> bool:
        try:
            row = (
                (
                    await self._session.execute(
                        select(auth_session)
                        .where(auth_session.c.id == session_id)
                        .with_for_update()
                    )
                )
                .mappings()
                .first()
            )
            if row is None:
                return False
            record = _session_from_mapping(row)
            if record.revoked_at is not None:
                return False
            await self._session.execute(
                update(auth_session)
                .where(auth_session.c.id == session_id)
                .values(
                    revoked_at=now,
                    revoked_reason=reason,
                    version=auth_session.c.version + 1,
                )
            )
            await self._session.execute(
                update(session_token)
                .where(
                    session_token.c.session_id == session_id,
                    session_token.c.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            return True
        except IntegrityError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise AuthUnavailable from exc

    async def _revoke_matching(
        self,
        condition: ColumnElement[bool],
        *,
        reason: str,
        now: datetime,
    ) -> list[UUID]:
        try:
            ids = list(
                (
                    await self._session.execute(
                        select(auth_session.c.id)
                        .where(
                            condition,
                            auth_session.c.revoked_at.is_(None),
                        )
                        .order_by(auth_session.c.id)
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )
            if not ids:
                return []
            await self._session.execute(
                update(auth_session)
                .where(
                    auth_session.c.id.in_(ids),
                    auth_session.c.revoked_at.is_(None),
                )
                .values(
                    revoked_at=now,
                    revoked_reason=reason,
                    version=auth_session.c.version + 1,
                )
            )
            await self._session.execute(
                update(session_token)
                .where(
                    session_token.c.session_id.in_(ids),
                    session_token.c.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            return ids
        except IntegrityError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise AuthUnavailable from exc

    async def revoke_sessions_for_device(
        self, device_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]:
        return await self._revoke_matching(
            auth_session.c.device_id == device_id,
            reason=reason,
            now=now,
        )

    async def revoke_sessions_for_credential(
        self, credential_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]:
        return await self._revoke_matching(
            auth_session.c.initial_credential_id == credential_id,
            reason=reason,
            now=now,
        )

    async def revoke_all_sessions(
        self, owner_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]:
        return await self._revoke_matching(
            auth_session.c.owner_id == owner_id,
            reason=reason,
            now=now,
        )

    async def list_sessions(self, owner_id: UUID) -> list[SessionRecord]:
        try:
            rows = (
                (
                    await self._session.execute(
                        select(auth_session)
                        .where(
                            auth_session.c.owner_id == owner_id,
                            auth_session.c.revoked_at.is_(None),
                        )
                        .order_by(auth_session.c.issued_at.desc())
                    )
                )
                .mappings()
                .all()
            )
        except IntegrityError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise AuthUnavailable from exc
        return [_session_from_mapping(row) for row in rows]

    async def prune_expired_sessions(
        self,
        *,
        now: datetime,
        idle_cutoff: datetime | None = None,
        retention_grace_seconds: int = 0,
    ) -> int:
        if retention_grace_seconds < 0:
            raise ValueError("retention_grace_seconds must be non-negative")
        threshold = now - timedelta(seconds=retention_grace_seconds)
        session_conditions = [
            auth_session.c.absolute_expires_at <= threshold,
            and_(
                auth_session.c.revoked_at.is_not(None),
                auth_session.c.revoked_at <= threshold,
            ),
        ]
        if idle_cutoff is not None:
            idle_threshold = idle_cutoff - timedelta(seconds=retention_grace_seconds)
            session_conditions.append(auth_session.c.last_activity_at <= idle_threshold)
        session_eligible = or_(*session_conditions)
        try:
            await self._session.execute(
                delete(session_token).where(
                    or_(
                        session_token.c.session_id.in_(
                            select(auth_session.c.id).where(session_eligible)
                        ),
                        and_(
                            session_token.c.retired_at.is_not(None),
                            session_token.c.grace_expires_at <= threshold,
                        ),
                        and_(
                            session_token.c.revoked_at.is_not(None),
                            session_token.c.revoked_at <= threshold,
                        ),
                    )
                )
            )
            result = await self._session.execute(
                delete(auth_session).where(session_eligible)
            )
            return affected_rows(result)
        except IntegrityError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise AuthUnavailable from exc


class PostgresSessionTokenStore:
    """Thin transaction owner around :class:`PostgresSessionTokenOps`."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[PostgresSessionTokenOps]:
        try:
            async with session_scope(self._sessions) as session, session.begin():
                yield PostgresSessionTokenOps(session)
        except IntegrityError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            raise AuthUnavailable from exc


@dataclass(frozen=True, slots=True)
class _StoredToken:
    id: UUID
    session_id: UUID
    token_hash: str
    csrf_hash: str
    issued_at: datetime
    retired_at: datetime | None
    grace_expires_at: datetime | None
    revoked_at: datetime | None


class MemorySessionTokenOps:
    """In-memory operations with PostgreSQL-equivalent semantics for tests."""

    def __init__(
        self,
        *,
        sessions: dict[UUID, SessionRecord] | None = None,
        tokens: dict[str, _StoredToken] | None = None,
    ) -> None:
        self._sessions = sessions if sessions is not None else {}
        self._tokens = tokens if tokens is not None else {}

    async def create_session(
        self, *, session: NewSession, token: NewSessionToken
    ) -> None:
        if session.id in self._sessions:
            raise IntegrityError(
                "auth_session insert", {}, ValueError("duplicate session id")
            )
        if token.token_hash in self._tokens:
            raise IntegrityError(
                "session_token insert", {}, ValueError("duplicate token_hash")
            )
        if any(existing.id == token.id for existing in self._tokens.values()):
            raise IntegrityError(
                "session_token insert", {}, ValueError("duplicate token id")
            )
        self._sessions[session.id] = SessionRecord(
            id=session.id,
            owner_id=session.owner_id,
            device_id=session.device_id,
            initial_credential_id=session.initial_credential_id,
            auth_method=session.auth_method,
            binding_level=session.binding_level,
            issued_at=session.issued_at,
            last_activity_at=session.last_activity_at,
            last_proof_at=session.last_proof_at,
            last_verified_at=session.last_verified_at,
            absolute_expires_at=session.absolute_expires_at,
            revoked_at=None,
            revoked_reason=None,
            recovery=session.recovery,
            version=session.version,
        )
        self._tokens[token.token_hash] = _StoredToken(
            id=token.id,
            session_id=session.id,
            token_hash=token.token_hash,
            csrf_hash=token.csrf_hash,
            issued_at=token.issued_at,
            retired_at=None,
            grace_expires_at=None,
            revoked_at=None,
        )

    async def find_token(self, token_hash: str) -> TokenSessionView | None:
        token = self._tokens.get(token_hash)
        if token is None:
            return None
        session = self._sessions.get(token.session_id)
        if session is None:
            return None
        return TokenSessionView(
            token_id=token.id,
            session_id=token.session_id,
            csrf_hash=token.csrf_hash,
            token_issued_at=token.issued_at,
            retired_at=token.retired_at,
            grace_expires_at=token.grace_expires_at,
            token_revoked_at=token.revoked_at,
            owner_id=session.owner_id,
            device_id=session.device_id,
            initial_credential_id=session.initial_credential_id,
            auth_method=session.auth_method,
            binding_level=session.binding_level,
            issued_at=session.issued_at,
            last_activity_at=session.last_activity_at,
            last_proof_at=session.last_proof_at,
            last_verified_at=session.last_verified_at,
            absolute_expires_at=session.absolute_expires_at,
            revoked_at=session.revoked_at,
            revoked_reason=session.revoked_reason,
            recovery=session.recovery,
            version=session.version,
        )

    async def lock_session(self, session_id: UUID) -> SessionRecord | None:
        return self._sessions.get(session_id)

    async def rotate_token(
        self,
        *,
        session_id: UUID,
        old_token_hash: str,
        new: NewSessionToken,
        now: datetime,
        grace_expires_at: datetime,
    ) -> bool:
        if grace_expires_at <= now:
            raise ValueError("grace_expires_at must be after now")
        session = self._sessions.get(session_id)
        if (
            session is None
            or session.revoked_at is not None
            or now >= session.absolute_expires_at
        ):
            return False
        old = self._tokens.get(old_token_hash)
        if (
            old is None
            or old.session_id != session_id
            or old.revoked_at is not None
            or old.retired_at is not None
        ):
            return False
        if new.token_hash in self._tokens:
            raise IntegrityError(
                "session_token insert", {}, ValueError("duplicate token_hash")
            )
        if any(existing.id == new.id for existing in self._tokens.values()):
            raise IntegrityError(
                "session_token insert", {}, ValueError("duplicate token id")
            )
        if any(
            token.session_id == session_id
            and token.retired_at is None
            and token.token_hash != old_token_hash
            for token in self._tokens.values()
        ):
            raise IntegrityError(
                "session_token insert", {}, ValueError("duplicate current token")
            )
        self._tokens[old_token_hash] = replace(
            old, retired_at=now, grace_expires_at=grace_expires_at
        )
        self._tokens[new.token_hash] = _StoredToken(
            id=new.id,
            session_id=session_id,
            token_hash=new.token_hash,
            csrf_hash=new.csrf_hash,
            issued_at=new.issued_at,
            retired_at=None,
            grace_expires_at=None,
            revoked_at=None,
        )
        self._sessions[session_id] = replace(session, version=session.version + 1)
        return True

    async def mark_verified(
        self, session_id: UUID, *, verified_at: datetime, now: datetime
    ) -> bool:
        session = self._sessions.get(session_id)
        if (
            session is None
            or session.revoked_at is not None
            or now >= session.absolute_expires_at
        ):
            return False
        self._sessions[session_id] = replace(
            session,
            last_verified_at=verified_at,
            version=session.version + 1,
        )
        return True

    async def record_activity(
        self, session_id: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool:
        session = self._sessions.get(session_id)
        if (
            session is None
            or session.revoked_at is not None
            or now >= session.absolute_expires_at
        ):
            return False
        if session.last_activity_at > now - timedelta(seconds=min_interval_seconds):
            return False
        self._sessions[session_id] = replace(session, last_activity_at=now)
        return True

    async def record_proof(
        self, session_id: UUID, *, now: datetime, min_interval_seconds: int
    ) -> bool:
        session = self._sessions.get(session_id)
        if (
            session is None
            or session.revoked_at is not None
            or now >= session.absolute_expires_at
        ):
            return False
        threshold = now - timedelta(seconds=min_interval_seconds)
        if session.last_proof_at is not None and session.last_proof_at > threshold:
            return False
        self._sessions[session_id] = replace(session, last_proof_at=now)
        return True

    async def revoke_session(
        self, session_id: UUID, *, reason: str, now: datetime
    ) -> bool:
        session = self._sessions.get(session_id)
        if session is None or session.revoked_at is not None:
            return False
        self._sessions[session_id] = replace(
            session,
            revoked_at=now,
            revoked_reason=reason,
            version=session.version + 1,
        )
        for key, token in list(self._tokens.items()):
            if token.session_id == session_id and token.revoked_at is None:
                self._tokens[key] = replace(token, revoked_at=now)
        return True

    async def _revoke_matching(
        self,
        predicate: Callable[[SessionRecord], bool],
        *,
        reason: str,
        now: datetime,
    ) -> list[UUID]:
        ids = sorted(
            session.id
            for session in self._sessions.values()
            if session.revoked_at is None and predicate(session)
        )
        if not ids:
            return []
        for session_id in ids:
            session = self._sessions[session_id]
            self._sessions[session_id] = replace(
                session,
                revoked_at=now,
                revoked_reason=reason,
                version=session.version + 1,
            )
        revoked = set(ids)
        for key, token in list(self._tokens.items()):
            if token.session_id in revoked and token.revoked_at is None:
                self._tokens[key] = replace(token, revoked_at=now)
        return ids

    async def revoke_sessions_for_device(
        self, device_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]:
        return await self._revoke_matching(
            lambda session: session.device_id == device_id,
            reason=reason,
            now=now,
        )

    async def revoke_sessions_for_credential(
        self, credential_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]:
        return await self._revoke_matching(
            lambda session: session.initial_credential_id == credential_id,
            reason=reason,
            now=now,
        )

    async def revoke_all_sessions(
        self, owner_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]:
        return await self._revoke_matching(
            lambda session: session.owner_id == owner_id,
            reason=reason,
            now=now,
        )

    async def list_sessions(self, owner_id: UUID) -> list[SessionRecord]:
        return sorted(
            (
                session
                for session in self._sessions.values()
                if session.owner_id == owner_id and session.revoked_at is None
            ),
            key=lambda session: session.issued_at,
            reverse=True,
        )

    async def prune_expired_sessions(
        self,
        *,
        now: datetime,
        idle_cutoff: datetime | None = None,
        retention_grace_seconds: int = 0,
    ) -> int:
        if retention_grace_seconds < 0:
            raise ValueError("retention_grace_seconds must be non-negative")
        threshold = now - timedelta(seconds=retention_grace_seconds)
        idle_threshold = (
            idle_cutoff - timedelta(seconds=retention_grace_seconds)
            if idle_cutoff is not None
            else None
        )

        def expired(session: SessionRecord) -> bool:
            return (
                session.absolute_expires_at <= threshold
                or (session.revoked_at is not None and session.revoked_at <= threshold)
                or (
                    idle_threshold is not None
                    and session.last_activity_at <= idle_threshold
                )
            )

        expired_ids = {
            session_id
            for session_id, session in self._sessions.items()
            if expired(session)
        }
        for key, token in list(self._tokens.items()):
            if (
                token.session_id in expired_ids
                or (
                    token.retired_at is not None
                    and token.grace_expires_at is not None
                    and token.grace_expires_at <= threshold
                )
                or (token.revoked_at is not None and token.revoked_at <= threshold)
            ):
                del self._tokens[key]
        for session_id in expired_ids:
            del self._sessions[session_id]
        return len(expired_ids)


class MemorySessionTokenStore:
    """Synthetic in-memory store; transactions roll back on exception."""

    def __init__(self) -> None:
        self.available = True
        self._lock = asyncio.Lock()
        self._sessions: dict[UUID, SessionRecord] = {}
        self._tokens: dict[str, _StoredToken] = {}

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[MemorySessionTokenOps]:
        if not self.available:
            raise AuthUnavailable
        async with self._lock:
            sessions = deepcopy(self._sessions)
            tokens = deepcopy(self._tokens)
            yield MemorySessionTokenOps(sessions=sessions, tokens=tokens)
            self._sessions = sessions
            self._tokens = tokens
