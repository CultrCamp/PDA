"""Composite normalized auth store across the four auth slices.

Unifies session/token, challenge/credential, device/revocation/meta and device
proof ``jti`` operations under one transaction seam so callers can mutate every
slice atomically and stay fail-closed on storage errors.
"""

from __future__ import annotations

import asyncio
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Mapping,
    Sequence,
)
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Protocol, cast
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_credentials import (
    ChallengeCredentialStoreOperations,
    ChallengeRecord,
    MemoryChallengeCredentialOps,
    PasskeyCredentialRecord,
    PostgresChallengeCredentialOps,
    RecoveryCodeRecord,
    SetupTokenRecord,
)
from pda_persistence.auth_credentials import (
    _MemoryState as _CredentialsMemoryState,
)
from pda_persistence.auth_devices import (
    AuthAuditRecord,
    DeviceKeyRevocationMetaOperations,
    MemoryDeviceRevocationOps,
    OwnerRecord,
    PostgresDeviceRevocationOps,
)
from pda_persistence.auth_devices import _MemoryState as _DevicesMemoryState
from pda_persistence.auth_proof import (
    JtiReplayStore,
    MemoryJtiReplayOps,
    PostgresJtiReplayOps,
    _MemoryJtiState,
)
from pda_persistence.auth_sessions import (
    MemorySessionTokenOps,
    PostgresSessionTokenOps,
    SessionRecord,
    SessionTokenOperations,
    _StoredToken,
)
from pda_persistence.db import session_scope
from pda_persistence.schema import auth_challenge

_DB_ERRORS = (SQLAlchemyError, OSError, TimeoutError)


def _challenge_from_mapping(row: Mapping[str, Any]) -> ChallengeRecord:
    return ChallengeRecord(
        id=row["id"],
        purpose=row["purpose"],
        challenge_hash=row["challenge_hash"],
        state=dict(row["state"] or {}),
        binding_type=row["binding_type"],
        binding_id=row["binding_id"],
        session_id=row["session_id"],
        device_id=row["device_id"],
        action_hash=row["action_hash"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        consumed_at=row["consumed_at"],
    )


async def _postgres_get_challenge(
    session: AsyncSession, challenge_hash: str
) -> ChallengeRecord | None:
    try:
        row = (
            (
                await session.execute(
                    select(auth_challenge).where(
                        auth_challenge.c.challenge_hash == challenge_hash
                    )
                )
            )
            .mappings()
            .first()
        )
    except _DB_ERRORS as exc:
        raise AuthUnavailable from exc
    return None if row is None else _challenge_from_mapping(row)


@dataclass(frozen=True, slots=True)
class NormalizedAuthTx:
    """One transaction exposing all four normalized auth slices."""

    sessions: SessionTokenOperations
    credentials: ChallengeCredentialStoreOperations
    devices: DeviceKeyRevocationMetaOperations
    jti: JtiReplayStore
    _challenge_lookup: Callable[[str], Awaitable[ChallengeRecord | None]] | None = None

    async def append_audit(self, record: AuthAuditRecord) -> None:
        await self.devices.append_audit(record)

    async def get_challenge_by_hash(
        self, challenge_hash: str
    ) -> ChallengeRecord | None:
        if self._challenge_lookup is None:
            raise AuthUnavailable
        return await self._challenge_lookup(challenge_hash)

    async def get_challenge(self, challenge_hash: str) -> ChallengeRecord | None:
        return await self.get_challenge_by_hash(challenge_hash)


class NormalizedAuthStoreProtocol(Protocol):
    def transaction(self) -> AbstractAsyncContextManager[NormalizedAuthTx]: ...


class PostgresNormalizedAuthStore:
    """PostgreSQL transaction owner binding all slices to one AsyncSession."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[NormalizedAuthTx]:
        try:
            async with session_scope(self._sessions) as session, session.begin():

                async def lookup(
                    challenge_hash: str,
                ) -> ChallengeRecord | None:
                    return await _postgres_get_challenge(session, challenge_hash)

                yield NormalizedAuthTx(
                    sessions=PostgresSessionTokenOps(session),
                    credentials=PostgresChallengeCredentialOps(session),
                    # The decorator on PostgresDeviceRevocationOps widens the
                    # return annotation to Awaitable; every method is awaited.
                    devices=cast(
                        DeviceKeyRevocationMetaOperations,
                        PostgresDeviceRevocationOps(session),
                    ),
                    jti=PostgresJtiReplayOps(session),
                    _challenge_lookup=lookup,
                )
        except IntegrityError:
            raise
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc


@dataclass
class _NormalizedMemoryState:
    sessions: dict[UUID, SessionRecord] = field(default_factory=dict)
    tokens: dict[str, _StoredToken] = field(default_factory=dict)
    credentials: _CredentialsMemoryState = field(
        default_factory=_CredentialsMemoryState
    )
    devices: _DevicesMemoryState = field(default_factory=_DevicesMemoryState)
    jti: _MemoryJtiState = field(default_factory=_MemoryJtiState)


class _MemoryNormalizedDeviceOps(MemoryDeviceRevocationOps):
    """Device ops keeping the credential slice's owner registry in sync."""

    def __init__(
        self,
        *,
        credentials_state: _CredentialsMemoryState,
        state: _DevicesMemoryState,
    ) -> None:
        super().__init__(_state=state)
        self._credentials_state = credentials_state

    async def create_owner(
        self,
        owner_id: UUID,
        *,
        now: datetime,
        display_name: str | None = None,
    ) -> bool:
        created = await super().create_owner(
            owner_id, now=now, display_name=display_name
        )
        if created:
            self._credentials_state.owner_ids.add(owner_id)
        return created


class MemoryNormalizedAuthStore:
    """In-memory composite store with one lock and four-slice rollback."""

    def __init__(self) -> None:
        self.available = True
        self.pending_owner_id: UUID = uuid4()
        self._lock = asyncio.Lock()
        self._state = _NormalizedMemoryState()

    @property
    def audit_records(self) -> list[AuthAuditRecord]:
        return list(self._state.devices.audits)

    @property
    def owner_id(self) -> UUID | None:
        owner = self._state.devices.owner
        return owner.id if owner is not None else None

    def clear_audit(self) -> None:
        self._state.devices.audits.clear()

    async def clear_owner(self) -> None:
        async with self._lock:
            self._state.devices.owner = None
            self._state.credentials.owner_ids.clear()

    def list_raw_attempts(self) -> list[tuple[str, datetime]]:
        return [
            (bucket, occurred_at)
            for _, bucket, occurred_at in self._state.credentials.attempts
        ]

    def seed_attempts(
        self, bucket_hash: str, times: Sequence[datetime]
    ) -> None:
        for occurred_at in times:
            attempt_id = self._state.credentials.next_attempt_id
            self._state.credentials.next_attempt_id += 1
            self._state.credentials.attempts.append(
                (attempt_id, bucket_hash, occurred_at)
            )

    async def update_sessions(self, **changes: Any) -> None:
        async with self._lock:
            for session_id, record in list(self._state.sessions.items()):
                self._state.sessions[session_id] = replace(record, **changes)

    async def update_challenges(self, **changes: Any) -> None:
        async with self._lock:
            for challenge_hash, record in list(
                self._state.credentials.challenges.items()
            ):
                self._state.credentials.challenges[challenge_hash] = replace(
                    record, **changes
                )

    async def update_setup_tokens(self, **changes: Any) -> None:
        async with self._lock:
            for token_hash, record in list(
                self._state.credentials.setup_tokens.items()
            ):
                self._state.credentials.setup_tokens[token_hash] = replace(
                    record, **changes
                )

    async def update_recovery_codes(self, **changes: Any) -> None:
        async with self._lock:
            for code_id, record in list(
                self._state.credentials.recovery_codes.items()
            ):
                self._state.credentials.recovery_codes[code_id] = replace(
                    record, **changes
                )

    async def seed_owner(self, owner_id: UUID, *, now: datetime) -> None:
        """Seed the singleton owner in both device and credential slices."""
        async with self._lock:
            existing = self._state.devices.owner
            if existing is not None and existing.id != owner_id:
                raise AuthUnavailable
            self._state.devices.owner = OwnerRecord(
                id=owner_id,
                display_name=existing.display_name if existing is not None else None,
                created_at=existing.created_at if existing is not None else now,
                updated_at=existing.updated_at if existing is not None else None,
            )
            self._state.credentials.owner_ids.add(owner_id)

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[NormalizedAuthTx]:
        if not self.available:
            raise AuthUnavailable
        async with self._lock:
            working = deepcopy(self._state)
            yield self._build_tx(working)
            self._state = working

    def _build_tx(self, state: _NormalizedMemoryState) -> NormalizedAuthTx:
        async def lookup(challenge_hash: str) -> ChallengeRecord | None:
            return state.credentials.challenges.get(challenge_hash)

        return NormalizedAuthTx(
            sessions=MemorySessionTokenOps(
                sessions=state.sessions,
                tokens=state.tokens,
            ),
            credentials=MemoryChallengeCredentialOps(state.credentials),
            devices=_MemoryNormalizedDeviceOps(
                credentials_state=state.credentials,
                state=state.devices,
            ),
            jti=MemoryJtiReplayOps(state.jti),
            _challenge_lookup=lookup,
        )

    def list_raw_sessions(self) -> list[SessionRecord]:
        return sorted(
            self._state.sessions.values(),
            key=lambda session: (session.issued_at, str(session.id)),
        )

    def list_raw_tokens(self) -> list[_StoredToken]:
        return sorted(
            self._state.tokens.values(),
            key=lambda token: (token.issued_at, str(token.id)),
        )

    def list_raw_challenges(self) -> list[ChallengeRecord]:
        return sorted(
            self._state.credentials.challenges.values(),
            key=lambda challenge: (challenge.created_at, str(challenge.id)),
        )

    def list_raw_credentials(self) -> list[PasskeyCredentialRecord]:
        return sorted(
            self._state.credentials.credentials.values(),
            key=lambda credential: (credential.created_at, str(credential.id)),
        )

    def list_raw_recovery_codes(self) -> list[RecoveryCodeRecord]:
        return sorted(
            self._state.credentials.recovery_codes.values(),
            key=lambda code: (code.created_at, str(code.id)),
        )

    def list_raw_setup_tokens(self) -> list[SetupTokenRecord]:
        return sorted(
            self._state.credentials.setup_tokens.values(),
            key=lambda token: token.token_hash,
        )
