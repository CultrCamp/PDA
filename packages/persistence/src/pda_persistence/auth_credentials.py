"""Normalized auth challenge, credential, recovery, setup and rate-limit operations.

Only hashes are persisted for challenges, recovery codes and setup tokens. All
time-sensitive operations take ``now`` from the caller so tests and services
share one explicit UTC clock. PostgreSQL mutations use conditional updates or
row/advisory locks so concurrent callers observe one consistent winner.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol
from uuid import UUID, uuid4

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_persistence.auth import AuthUnavailable
from pda_persistence.db import affected_rows, session_scope
from pda_persistence.schema import (
    auth_attempt,
    auth_challenge,
    auth_session,
    owner,
    passkey_credential,
    recovery_code,
    setup_token,
)

_DB_ERRORS = (SQLAlchemyError, OSError, TimeoutError, ValueError)


@dataclass(frozen=True, slots=True)
class NewChallenge:
    purpose: str
    challenge_hash: str
    binding_type: str
    binding_id: str
    created_at: datetime
    expires_at: datetime
    session_id: UUID | None = None
    device_id: UUID | None = None
    action_hash: str | None = None
    state: dict[str, Any] = field(default_factory=dict)
    id: UUID = field(default_factory=uuid4)


@dataclass(frozen=True, slots=True)
class ChallengeRecord:
    id: UUID
    purpose: str
    challenge_hash: str
    state: dict[str, Any]
    binding_type: str
    binding_id: str
    session_id: UUID | None
    device_id: UUID | None
    action_hash: str | None
    created_at: datetime
    expires_at: datetime
    consumed_at: datetime | None


@dataclass(frozen=True, slots=True)
class NewPasskeyCredential:
    owner_id: UUID
    credential_id: str
    public_key: bytes
    created_at: datetime
    id: UUID = field(default_factory=uuid4)
    aaguid: UUID | None = None
    transports: list[str] = field(default_factory=list)
    sign_count: int = 0
    flags: int = 0
    backup_eligible: bool | None = None
    backup_state: bool | None = None
    label: str = "Passkey"


@dataclass(frozen=True, slots=True)
class PasskeyCredentialRecord:
    id: UUID
    owner_id: UUID
    credential_id: str
    public_key: bytes
    aaguid: UUID | None
    transports: list[str]
    sign_count: int
    flags: int
    backup_eligible: bool | None
    backup_state: bool | None
    label: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None
    revoked_reason: str | None


@dataclass(frozen=True, slots=True)
class NewRecoveryCode:
    salt: str
    digest: str
    expires_at: datetime
    id: UUID = field(default_factory=uuid4)


@dataclass(frozen=True, slots=True)
class RecoveryCodeRecord:
    id: UUID
    owner_id: UUID
    generation: int
    salt: str
    digest: str
    created_at: datetime
    expires_at: datetime
    used_at: datetime | None
    revoked_at: datetime | None


@dataclass(frozen=True, slots=True)
class SetupTokenRecord:
    token_hash: str
    expires_at: datetime
    consumed_at: datetime | None


CredentialRevokeStatus = Literal[
    "not_found", "already_revoked", "last_active", "revoked"
]


class ChallengeCredentialStoreOperations(Protocol):
    async def insert_challenge(self, challenge: NewChallenge) -> bool: ...

    async def count_active_challenges(
        self,
        *,
        now: datetime,
        session_id: UUID | None = None,
        device_id: UUID | None = None,
    ) -> int: ...

    async def consume_challenge(
        self,
        *,
        challenge_hash: str,
        purpose: str,
        binding_type: str,
        binding_id: str,
        session_id: UUID | None,
        device_id: UUID | None,
        action_hash: str | None,
        now: datetime,
    ) -> ChallengeRecord | None: ...

    async def invalidate_challenges(
        self,
        *,
        now: datetime,
        session_id: UUID | None = None,
        device_id: UUID | None = None,
        credential_id: UUID | None = None,
        all_challenges: bool = False,
    ) -> int: ...

    async def insert_credential(self, credential: NewPasskeyCredential) -> bool: ...

    async def get_credential_by_credential_id(
        self, credential_id: str
    ) -> PasskeyCredentialRecord | None: ...

    async def get_credential(
        self, credential_id: UUID
    ) -> PasskeyCredentialRecord | None: ...

    async def list_credentials(
        self, owner_id: UUID, *, active_only: bool = False
    ) -> list[PasskeyCredentialRecord]: ...

    async def update_credential_assertion(
        self,
        credential_id: UUID,
        *,
        sign_count: int,
        flags: int,
        backup_eligible: bool | None,
        backup_state: bool | None,
        last_used_at: datetime,
        now: datetime,
    ) -> bool: ...

    async def revoke_credential(
        self,
        credential_id: UUID,
        *,
        reason: str,
        now: datetime,
        allow_last_active: bool = False,
    ) -> CredentialRevokeStatus: ...

    async def revoke_all_credentials(
        self, owner_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]: ...

    async def replace_recovery_codes(
        self,
        owner_id: UUID,
        *,
        records: Sequence[NewRecoveryCode],
        now: datetime,
    ) -> int: ...

    async def list_active_recovery_codes(
        self, owner_id: UUID, *, now: datetime
    ) -> list[RecoveryCodeRecord]: ...

    async def consume_recovery_code(self, code_id: UUID, *, now: datetime) -> bool: ...

    async def revoke_recovery_codes(self, owner_id: UUID, *, now: datetime) -> int: ...

    async def get_setup_token(self, token_hash: str) -> SetupTokenRecord | None: ...

    async def has_active_setup_token(self, *, now: datetime) -> bool: ...

    async def replace_setup_token(
        self, *, token_hash: str, expires_at: datetime, now: datetime
    ) -> bool: ...

    async def consume_setup_token(self, token_hash: str, *, now: datetime) -> bool: ...

    async def invalidate_setup_tokens(self, *, now: datetime) -> int: ...

    async def count_attempts(
        self,
        *,
        bucket_hash: str,
        now: datetime,
        window_seconds: int,
    ) -> int: ...

    async def record_attempt(self, *, bucket_hash: str, now: datetime) -> None: ...

    async def try_record_attempt(
        self,
        *,
        bucket_hash: str,
        now: datetime,
        limit: int,
        window_seconds: int,
    ) -> bool: ...

    async def prune_attempts(self, *, now: datetime, window_seconds: int) -> int: ...


# ---------------------------------------------------------------------------
# PostgreSQL implementation
# ---------------------------------------------------------------------------


def _challenge_record(row: Mapping[str, Any]) -> ChallengeRecord:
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


def _credential_record(row: Mapping[str, Any]) -> PasskeyCredentialRecord:
    return PasskeyCredentialRecord(
        id=row["id"],
        owner_id=row["owner_id"],
        credential_id=row["credential_id"],
        public_key=bytes(row["public_key"]),
        aaguid=row["aaguid"],
        transports=list(row["transports"] or []),
        sign_count=int(row["sign_count"]),
        flags=int(row["flags"]),
        backup_eligible=row["backup_eligible"],
        backup_state=row["backup_state"],
        label=row["label"],
        created_at=row["created_at"],
        last_used_at=row["last_used_at"],
        revoked_at=row["revoked_at"],
        revoked_reason=row["revoked_reason"],
    )


def _recovery_record(row: Mapping[str, Any]) -> RecoveryCodeRecord:
    return RecoveryCodeRecord(
        id=row["id"],
        owner_id=row["owner_id"],
        generation=int(row["generation"]),
        salt=row["salt"],
        digest=row["digest"],
        created_at=row["created_at"],
        expires_at=row["expires_at"],
        used_at=row["used_at"],
        revoked_at=row["revoked_at"],
    )


def _setup_token_record(row: Mapping[str, Any]) -> SetupTokenRecord:
    return SetupTokenRecord(
        token_hash=row["token_hash"],
        expires_at=row["expires_at"],
        consumed_at=row["consumed_at"],
    )


class PostgresChallengeCredentialOps:
    """Operations bound to one AsyncSession/transaction."""

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def insert_challenge(self, challenge: NewChallenge) -> bool:
        statement = (
            insert(auth_challenge)
            .values(
                id=challenge.id,
                purpose=challenge.purpose,
                challenge_hash=challenge.challenge_hash,
                state=challenge.state,
                binding_type=challenge.binding_type,
                binding_id=challenge.binding_id,
                session_id=challenge.session_id,
                device_id=challenge.device_id,
                action_hash=challenge.action_hash,
                created_at=challenge.created_at,
                expires_at=challenge.expires_at,
                consumed_at=None,
            )
            .on_conflict_do_nothing(index_elements=["challenge_hash"])
            .returning(auth_challenge.c.id)
        )
        try:
            inserted = await self._session.scalar(statement)
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return inserted is not None

    async def count_active_challenges(
        self,
        *,
        now: datetime,
        session_id: UUID | None = None,
        device_id: UUID | None = None,
    ) -> int:
        conditions = [
            auth_challenge.c.consumed_at.is_(None),
            auth_challenge.c.expires_at > now,
        ]
        if session_id is not None:
            conditions.append(auth_challenge.c.session_id == session_id)
        if device_id is not None:
            conditions.append(auth_challenge.c.device_id == device_id)
        try:
            count = await self._session.scalar(
                select(func.count()).select_from(auth_challenge).where(*conditions)
            )
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return int(count or 0)

    async def consume_challenge(
        self,
        *,
        challenge_hash: str,
        purpose: str,
        binding_type: str,
        binding_id: str,
        session_id: UUID | None,
        device_id: UUID | None,
        action_hash: str | None,
        now: datetime,
    ) -> ChallengeRecord | None:
        statement = (
            update(auth_challenge)
            .where(
                auth_challenge.c.challenge_hash == challenge_hash,
                auth_challenge.c.consumed_at.is_(None),
                auth_challenge.c.expires_at > now,
                auth_challenge.c.purpose == purpose,
                auth_challenge.c.binding_type == binding_type,
                auth_challenge.c.binding_id == binding_id,
                auth_challenge.c.session_id.is_not_distinct_from(session_id),
                auth_challenge.c.device_id.is_not_distinct_from(device_id),
                auth_challenge.c.action_hash.is_not_distinct_from(action_hash),
            )
            .values(consumed_at=now)
            .returning(auth_challenge)
        )
        try:
            row = (await self._session.execute(statement)).mappings().first()
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return None if row is None else _challenge_record(row)

    async def invalidate_challenges(
        self,
        *,
        now: datetime,
        session_id: UUID | None = None,
        device_id: UUID | None = None,
        credential_id: UUID | None = None,
        all_challenges: bool = False,
    ) -> int:
        conditions = [auth_challenge.c.consumed_at.is_(None)]
        if not all_challenges:
            scoped = []
            if session_id is not None:
                scoped.append(auth_challenge.c.session_id == session_id)
            if device_id is not None:
                scoped.append(auth_challenge.c.device_id == device_id)
            if credential_id is not None:
                credential_sessions = select(auth_session.c.id).where(
                    auth_session.c.initial_credential_id == credential_id
                )
                scoped.append(auth_challenge.c.session_id.in_(credential_sessions))
                scoped.append(auth_challenge.c.binding_id == str(credential_id))
            if not scoped:
                return 0
            conditions.append(or_(*scoped))
        statement = update(auth_challenge).where(*conditions).values(consumed_at=now)
        try:
            result = await self._session.execute(statement)
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return affected_rows(result)

    async def insert_credential(self, credential: NewPasskeyCredential) -> bool:
        statement = (
            insert(passkey_credential)
            .values(
                id=credential.id,
                owner_id=credential.owner_id,
                credential_id=credential.credential_id,
                public_key=credential.public_key,
                aaguid=credential.aaguid,
                transports=list(credential.transports),
                sign_count=credential.sign_count,
                flags=credential.flags,
                backup_eligible=credential.backup_eligible,
                backup_state=credential.backup_state,
                label=credential.label,
                created_at=credential.created_at,
                last_used_at=None,
                revoked_at=None,
                revoked_reason=None,
            )
            .on_conflict_do_nothing(index_elements=["credential_id"])
            .returning(passkey_credential.c.id)
        )
        try:
            inserted = await self._session.scalar(statement)
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return inserted is not None

    async def get_credential_by_credential_id(
        self, credential_id: str
    ) -> PasskeyCredentialRecord | None:
        try:
            row = (
                (
                    await self._session.execute(
                        select(passkey_credential).where(
                            passkey_credential.c.credential_id == credential_id
                        )
                    )
                )
                .mappings()
                .first()
            )
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return None if row is None else _credential_record(row)

    async def get_credential(
        self, credential_id: UUID
    ) -> PasskeyCredentialRecord | None:
        try:
            row = (
                (
                    await self._session.execute(
                        select(passkey_credential).where(
                            passkey_credential.c.id == credential_id
                        )
                    )
                )
                .mappings()
                .first()
            )
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return None if row is None else _credential_record(row)

    async def list_credentials(
        self, owner_id: UUID, *, active_only: bool = False
    ) -> list[PasskeyCredentialRecord]:
        conditions = [passkey_credential.c.owner_id == owner_id]
        if active_only:
            conditions.append(passkey_credential.c.revoked_at.is_(None))
        statement = (
            select(passkey_credential)
            .where(*conditions)
            .order_by(passkey_credential.c.created_at, passkey_credential.c.id)
        )
        try:
            rows = (await self._session.execute(statement)).mappings().all()
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return [_credential_record(row) for row in rows]

    async def update_credential_assertion(
        self,
        credential_id: UUID,
        *,
        sign_count: int,
        flags: int,
        backup_eligible: bool | None,
        backup_state: bool | None,
        last_used_at: datetime,
        now: datetime,
    ) -> bool:
        del now
        if sign_count == 0:
            counter_condition = passkey_credential.c.sign_count == 0
        else:
            counter_condition = passkey_credential.c.sign_count < sign_count
        statement = (
            update(passkey_credential)
            .where(
                passkey_credential.c.id == credential_id,
                passkey_credential.c.revoked_at.is_(None),
                counter_condition,
            )
            .values(
                sign_count=sign_count,
                flags=flags,
                backup_eligible=backup_eligible,
                backup_state=backup_state,
                last_used_at=last_used_at,
            )
            .returning(passkey_credential.c.id)
        )
        try:
            updated = await self._session.scalar(statement)
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return updated is not None

    async def revoke_credential(
        self,
        credential_id: UUID,
        *,
        reason: str,
        now: datetime,
        allow_last_active: bool = False,
    ) -> CredentialRevokeStatus:
        try:
            target = (
                await self._session.execute(
                    select(
                        passkey_credential.c.owner_id,
                        passkey_credential.c.revoked_at,
                    ).where(passkey_credential.c.id == credential_id)
                )
            ).first()
            if target is None:
                return "not_found"
            if target.revoked_at is not None:
                return "already_revoked"
            active_ids = list(
                (
                    await self._session.execute(
                        select(passkey_credential.c.id)
                        .where(
                            passkey_credential.c.owner_id == target.owner_id,
                            passkey_credential.c.revoked_at.is_(None),
                        )
                        .order_by(passkey_credential.c.id)
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )
            if credential_id not in active_ids:
                status = (
                    await self._session.execute(
                        select(passkey_credential.c.revoked_at).where(
                            passkey_credential.c.id == credential_id
                        )
                    )
                ).first()
                if status is None:
                    return "not_found"
                return (
                    "already_revoked" if status.revoked_at is not None else "not_found"
                )
            if not allow_last_active and len(active_ids) <= 1:
                return "last_active"
            revoked = await self._session.scalar(
                update(passkey_credential)
                .where(
                    passkey_credential.c.id == credential_id,
                    passkey_credential.c.revoked_at.is_(None),
                )
                .values(revoked_at=now, revoked_reason=reason)
                .returning(passkey_credential.c.id)
            )
            return "revoked" if revoked is not None else "already_revoked"
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc

    async def revoke_all_credentials(
        self, owner_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]:
        try:
            rows = (
                (
                    await self._session.execute(
                        update(passkey_credential)
                        .where(
                            passkey_credential.c.owner_id == owner_id,
                            passkey_credential.c.revoked_at.is_(None),
                        )
                        .values(revoked_at=now, revoked_reason=reason)
                        .returning(passkey_credential.c.id)
                    )
                )
                .scalars()
                .all()
            )
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return list(rows)

    async def replace_recovery_codes(
        self,
        owner_id: UUID,
        *,
        records: Sequence[NewRecoveryCode],
        now: datetime,
    ) -> int:
        try:
            locked_owner = await self._session.scalar(
                select(owner.c.id).where(owner.c.id == owner_id).with_for_update()
            )
            if locked_owner is None:
                raise AuthUnavailable
            highest = await self._session.scalar(
                select(func.coalesce(func.max(recovery_code.c.generation), 0)).where(
                    recovery_code.c.owner_id == owner_id
                )
            )
            generation = int(highest or 0) + 1
            await self._session.execute(
                update(recovery_code)
                .where(
                    recovery_code.c.owner_id == owner_id,
                    recovery_code.c.used_at.is_(None),
                    recovery_code.c.revoked_at.is_(None),
                )
                .values(revoked_at=now)
            )
            if records:
                await self._session.execute(
                    insert(recovery_code).values(
                        [
                            {
                                "id": record.id,
                                "owner_id": owner_id,
                                "generation": generation,
                                "salt": record.salt,
                                "digest": record.digest,
                                "created_at": now,
                                "expires_at": record.expires_at,
                                "used_at": None,
                                "revoked_at": None,
                            }
                            for record in records
                        ]
                    )
                )
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return generation

    async def list_active_recovery_codes(
        self, owner_id: UUID, *, now: datetime
    ) -> list[RecoveryCodeRecord]:
        statement = (
            select(recovery_code)
            .where(
                recovery_code.c.owner_id == owner_id,
                recovery_code.c.used_at.is_(None),
                recovery_code.c.revoked_at.is_(None),
                recovery_code.c.expires_at > now,
            )
            .order_by(recovery_code.c.created_at, recovery_code.c.id)
        )
        try:
            rows = (await self._session.execute(statement)).mappings().all()
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return [_recovery_record(row) for row in rows]

    async def consume_recovery_code(self, code_id: UUID, *, now: datetime) -> bool:
        statement = (
            update(recovery_code)
            .where(
                recovery_code.c.id == code_id,
                recovery_code.c.used_at.is_(None),
                recovery_code.c.revoked_at.is_(None),
                recovery_code.c.expires_at > now,
            )
            .values(used_at=now)
            .returning(recovery_code.c.id)
        )
        try:
            consumed = await self._session.scalar(statement)
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return consumed is not None

    async def revoke_recovery_codes(self, owner_id: UUID, *, now: datetime) -> int:
        statement = (
            update(recovery_code)
            .where(
                recovery_code.c.owner_id == owner_id,
                recovery_code.c.used_at.is_(None),
                recovery_code.c.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        try:
            result = await self._session.execute(statement)
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return affected_rows(result)

    async def get_setup_token(self, token_hash: str) -> SetupTokenRecord | None:
        try:
            row = (
                (
                    await self._session.execute(
                        select(setup_token).where(
                            setup_token.c.token_hash == token_hash
                        )
                    )
                )
                .mappings()
                .first()
            )
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return None if row is None else _setup_token_record(row)

    async def has_active_setup_token(self, *, now: datetime) -> bool:
        try:
            token_hash = await self._session.scalar(
                select(setup_token.c.token_hash)
                .where(
                    setup_token.c.consumed_at.is_(None),
                    setup_token.c.expires_at > now,
                )
                .limit(1)
            )
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return token_hash is not None

    async def replace_setup_token(
        self, *, token_hash: str, expires_at: datetime, now: datetime
    ) -> bool:
        try:
            # Serialize setup token issuance across instances even while the
            # owner table is still empty.
            await self._session.execute(select(func.pg_advisory_xact_lock(8162296)))
            existing_owner = await self._session.scalar(select(owner.c.id).limit(1))
            if existing_owner is not None:
                return False
            await self._session.execute(
                update(setup_token)
                .where(setup_token.c.consumed_at.is_(None))
                .values(consumed_at=now)
            )
            await self._session.execute(
                setup_token.insert().values(
                    token_hash=token_hash,
                    expires_at=expires_at,
                    consumed_at=None,
                )
            )
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return True

    async def consume_setup_token(self, token_hash: str, *, now: datetime) -> bool:
        statement = (
            update(setup_token)
            .where(
                setup_token.c.token_hash == token_hash,
                setup_token.c.consumed_at.is_(None),
                setup_token.c.expires_at > now,
            )
            .values(consumed_at=now)
            .returning(setup_token.c.token_hash)
        )
        try:
            consumed = await self._session.scalar(statement)
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return consumed is not None

    async def invalidate_setup_tokens(self, *, now: datetime) -> int:
        statement = (
            update(setup_token)
            .where(setup_token.c.consumed_at.is_(None))
            .values(consumed_at=now)
        )
        try:
            result = await self._session.execute(statement)
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return affected_rows(result)

    async def count_attempts(
        self,
        *,
        bucket_hash: str,
        now: datetime,
        window_seconds: int,
    ) -> int:
        cutoff = now - timedelta(seconds=window_seconds)
        try:
            count = await self._session.scalar(
                select(func.count())
                .select_from(auth_attempt)
                .where(
                    auth_attempt.c.bucket_hash == bucket_hash,
                    auth_attempt.c.occurred_at > cutoff,
                )
            )
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return int(count or 0)

    async def record_attempt(self, *, bucket_hash: str, now: datetime) -> None:
        try:
            await self._session.execute(
                auth_attempt.insert().values(
                    bucket_hash=bucket_hash,
                    occurred_at=now,
                )
            )
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc

    async def try_record_attempt(
        self,
        *,
        bucket_hash: str,
        now: datetime,
        limit: int,
        window_seconds: int,
    ) -> bool:
        try:
            await self._session.execute(
                select(
                    func.pg_advisory_xact_lock(func.hashtextextended(bucket_hash, 0))
                )
            )
            cutoff = now - timedelta(seconds=window_seconds)
            count = await self._session.scalar(
                select(func.count())
                .select_from(auth_attempt)
                .where(
                    auth_attempt.c.bucket_hash == bucket_hash,
                    auth_attempt.c.occurred_at > cutoff,
                )
            )
            if int(count or 0) >= limit:
                return False
            await self._session.execute(
                auth_attempt.insert().values(
                    bucket_hash=bucket_hash,
                    occurred_at=now,
                )
            )
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return True

    async def prune_attempts(self, *, now: datetime, window_seconds: int) -> int:
        cutoff = now - timedelta(seconds=window_seconds)
        statement = delete(auth_attempt).where(auth_attempt.c.occurred_at <= cutoff)
        try:
            result = await self._session.execute(statement)
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc
        return affected_rows(result)


class PostgresChallengeCredentialStore:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    @asynccontextmanager
    async def transaction(
        self,
    ) -> AsyncGenerator[PostgresChallengeCredentialOps]:
        try:
            async with session_scope(self._sessions) as session, session.begin():
                yield PostgresChallengeCredentialOps(session)
        except _DB_ERRORS as exc:
            raise AuthUnavailable from exc


# ---------------------------------------------------------------------------
# In-memory implementation (contract parity; never a production fallback)
# ---------------------------------------------------------------------------


@dataclass
class _MemoryState:
    challenges: dict[str, ChallengeRecord] = field(default_factory=dict)
    credentials: dict[UUID, PasskeyCredentialRecord] = field(default_factory=dict)
    recovery_codes: dict[UUID, RecoveryCodeRecord] = field(default_factory=dict)
    setup_tokens: dict[str, SetupTokenRecord] = field(default_factory=dict)
    attempts: list[tuple[int, str, datetime]] = field(default_factory=list)
    next_attempt_id: int = 1
    owner_ids: set[UUID] = field(default_factory=set)


class MemoryChallengeCredentialOps:
    def __init__(self, state: _MemoryState | None = None) -> None:
        self._state = state if state is not None else _MemoryState()

    async def insert_challenge(self, challenge: NewChallenge) -> bool:
        if challenge.challenge_hash in self._state.challenges:
            return False
        self._state.challenges[challenge.challenge_hash] = ChallengeRecord(
            id=challenge.id,
            purpose=challenge.purpose,
            challenge_hash=challenge.challenge_hash,
            state=deepcopy(challenge.state),
            binding_type=challenge.binding_type,
            binding_id=challenge.binding_id,
            session_id=challenge.session_id,
            device_id=challenge.device_id,
            action_hash=challenge.action_hash,
            created_at=challenge.created_at,
            expires_at=challenge.expires_at,
            consumed_at=None,
        )
        return True

    async def count_active_challenges(
        self,
        *,
        now: datetime,
        session_id: UUID | None = None,
        device_id: UUID | None = None,
    ) -> int:
        return sum(
            1
            for record in self._state.challenges.values()
            if record.consumed_at is None
            and record.expires_at > now
            and (session_id is None or record.session_id == session_id)
            and (device_id is None or record.device_id == device_id)
        )

    async def consume_challenge(
        self,
        *,
        challenge_hash: str,
        purpose: str,
        binding_type: str,
        binding_id: str,
        session_id: UUID | None,
        device_id: UUID | None,
        action_hash: str | None,
        now: datetime,
    ) -> ChallengeRecord | None:
        record = self._state.challenges.get(challenge_hash)
        if (
            record is None
            or record.consumed_at is not None
            or record.expires_at <= now
            or record.purpose != purpose
            or record.binding_type != binding_type
            or record.binding_id != binding_id
            or record.session_id != session_id
            or record.device_id != device_id
            or record.action_hash != action_hash
        ):
            return None
        consumed = replace(record, consumed_at=now)
        self._state.challenges[challenge_hash] = consumed
        return consumed

    async def invalidate_challenges(
        self,
        *,
        now: datetime,
        session_id: UUID | None = None,
        device_id: UUID | None = None,
        credential_id: UUID | None = None,
        all_challenges: bool = False,
    ) -> int:
        if (
            not all_challenges
            and session_id is None
            and device_id is None
            and credential_id is None
        ):
            return 0
        credential_binding = None if credential_id is None else str(credential_id)
        invalidated = 0
        for challenge_hash, record in list(self._state.challenges.items()):
            if record.consumed_at is not None:
                continue
            if not all_challenges:
                matches = (
                    (session_id is not None and record.session_id == session_id)
                    or (device_id is not None and record.device_id == device_id)
                    or (
                        credential_binding is not None
                        and record.binding_id == credential_binding
                    )
                )
                if not matches:
                    continue
            self._state.challenges[challenge_hash] = replace(record, consumed_at=now)
            invalidated += 1
        return invalidated

    async def insert_credential(self, credential: NewPasskeyCredential) -> bool:
        if any(
            existing.credential_id == credential.credential_id
            for existing in self._state.credentials.values()
        ):
            return False
        if credential.owner_id not in self._state.owner_ids:
            raise AuthUnavailable
        self._state.credentials[credential.id] = PasskeyCredentialRecord(
            id=credential.id,
            owner_id=credential.owner_id,
            credential_id=credential.credential_id,
            public_key=bytes(credential.public_key),
            aaguid=credential.aaguid,
            transports=list(credential.transports),
            sign_count=credential.sign_count,
            flags=credential.flags,
            backup_eligible=credential.backup_eligible,
            backup_state=credential.backup_state,
            label=credential.label,
            created_at=credential.created_at,
            last_used_at=None,
            revoked_at=None,
            revoked_reason=None,
        )
        return True

    async def get_credential_by_credential_id(
        self, credential_id: str
    ) -> PasskeyCredentialRecord | None:
        for record in self._state.credentials.values():
            if record.credential_id == credential_id:
                return record
        return None

    async def get_credential(
        self, credential_id: UUID
    ) -> PasskeyCredentialRecord | None:
        return self._state.credentials.get(credential_id)

    async def list_credentials(
        self, owner_id: UUID, *, active_only: bool = False
    ) -> list[PasskeyCredentialRecord]:
        records = [
            record
            for record in self._state.credentials.values()
            if record.owner_id == owner_id
            and (not active_only or record.revoked_at is None)
        ]
        records.sort(key=lambda record: (record.created_at, str(record.id)))
        return records

    async def update_credential_assertion(
        self,
        credential_id: UUID,
        *,
        sign_count: int,
        flags: int,
        backup_eligible: bool | None,
        backup_state: bool | None,
        last_used_at: datetime,
        now: datetime,
    ) -> bool:
        del now
        record = self._state.credentials.get(credential_id)
        if record is None or record.revoked_at is not None:
            return False
        if sign_count == 0:
            if record.sign_count != 0:
                return False
        elif sign_count <= record.sign_count:
            return False
        self._state.credentials[credential_id] = replace(
            record,
            sign_count=sign_count,
            flags=flags,
            backup_eligible=backup_eligible,
            backup_state=backup_state,
            last_used_at=last_used_at,
        )
        return True

    async def revoke_credential(
        self,
        credential_id: UUID,
        *,
        reason: str,
        now: datetime,
        allow_last_active: bool = False,
    ) -> CredentialRevokeStatus:
        record = self._state.credentials.get(credential_id)
        if record is None:
            return "not_found"
        if record.revoked_at is not None:
            return "already_revoked"
        active = sorted(
            (
                item
                for item in self._state.credentials.values()
                if item.owner_id == record.owner_id and item.revoked_at is None
            ),
            key=lambda item: str(item.id),
        )
        if not any(item.id == credential_id for item in active):
            return "already_revoked"
        if not allow_last_active and len(active) <= 1:
            return "last_active"
        self._state.credentials[credential_id] = replace(
            record, revoked_at=now, revoked_reason=reason
        )
        return "revoked"

    async def revoke_all_credentials(
        self, owner_id: UUID, *, reason: str, now: datetime
    ) -> list[UUID]:
        revoked: list[UUID] = []
        for credential_id, record in list(self._state.credentials.items()):
            if record.owner_id != owner_id or record.revoked_at is not None:
                continue
            self._state.credentials[credential_id] = replace(
                record, revoked_at=now, revoked_reason=reason
            )
            revoked.append(credential_id)
        return revoked

    async def replace_recovery_codes(
        self,
        owner_id: UUID,
        *,
        records: Sequence[NewRecoveryCode],
        now: datetime,
    ) -> int:
        if owner_id not in self._state.owner_ids:
            raise AuthUnavailable
        highest = max(
            (
                record.generation
                for record in self._state.recovery_codes.values()
                if record.owner_id == owner_id
            ),
            default=0,
        )
        generation = highest + 1
        for code_id, record in list(self._state.recovery_codes.items()):
            if (
                record.owner_id == owner_id
                and record.used_at is None
                and record.revoked_at is None
            ):
                self._state.recovery_codes[code_id] = replace(record, revoked_at=now)
        for record in records:
            if record.id in self._state.recovery_codes:
                raise AuthUnavailable
            self._state.recovery_codes[record.id] = RecoveryCodeRecord(
                id=record.id,
                owner_id=owner_id,
                generation=generation,
                salt=record.salt,
                digest=record.digest,
                created_at=now,
                expires_at=record.expires_at,
                used_at=None,
                revoked_at=None,
            )
        return generation

    async def list_active_recovery_codes(
        self, owner_id: UUID, *, now: datetime
    ) -> list[RecoveryCodeRecord]:
        records = [
            record
            for record in self._state.recovery_codes.values()
            if record.owner_id == owner_id
            and record.used_at is None
            and record.revoked_at is None
            and record.expires_at > now
        ]
        records.sort(key=lambda record: (record.created_at, str(record.id)))
        return records

    async def consume_recovery_code(self, code_id: UUID, *, now: datetime) -> bool:
        record = self._state.recovery_codes.get(code_id)
        if (
            record is None
            or record.used_at is not None
            or record.revoked_at is not None
            or record.expires_at <= now
        ):
            return False
        self._state.recovery_codes[code_id] = replace(record, used_at=now)
        return True

    async def revoke_recovery_codes(self, owner_id: UUID, *, now: datetime) -> int:
        revoked = 0
        for code_id, record in list(self._state.recovery_codes.items()):
            if (
                record.owner_id == owner_id
                and record.used_at is None
                and record.revoked_at is None
            ):
                self._state.recovery_codes[code_id] = replace(record, revoked_at=now)
                revoked += 1
        return revoked

    async def get_setup_token(self, token_hash: str) -> SetupTokenRecord | None:
        return self._state.setup_tokens.get(token_hash)

    async def has_active_setup_token(self, *, now: datetime) -> bool:
        return any(
            record.consumed_at is None and record.expires_at > now
            for record in self._state.setup_tokens.values()
        )

    async def replace_setup_token(
        self, *, token_hash: str, expires_at: datetime, now: datetime
    ) -> bool:
        if self._state.owner_ids:
            return False
        if token_hash in self._state.setup_tokens:
            raise AuthUnavailable
        for existing_hash, record in list(self._state.setup_tokens.items()):
            if record.consumed_at is None:
                self._state.setup_tokens[existing_hash] = replace(
                    record, consumed_at=now
                )
        self._state.setup_tokens[token_hash] = SetupTokenRecord(
            token_hash=token_hash,
            expires_at=expires_at,
            consumed_at=None,
        )
        return True

    async def consume_setup_token(self, token_hash: str, *, now: datetime) -> bool:
        record = self._state.setup_tokens.get(token_hash)
        if record is None or record.consumed_at is not None or record.expires_at <= now:
            return False
        self._state.setup_tokens[token_hash] = replace(record, consumed_at=now)
        return True

    async def invalidate_setup_tokens(self, *, now: datetime) -> int:
        invalidated = 0
        for token_hash, record in list(self._state.setup_tokens.items()):
            if record.consumed_at is None:
                self._state.setup_tokens[token_hash] = replace(record, consumed_at=now)
                invalidated += 1
        return invalidated

    async def count_attempts(
        self,
        *,
        bucket_hash: str,
        now: datetime,
        window_seconds: int,
    ) -> int:
        cutoff = now - timedelta(seconds=window_seconds)
        return sum(
            1
            for _, bucket, occurred_at in self._state.attempts
            if bucket == bucket_hash and occurred_at > cutoff
        )

    async def record_attempt(self, *, bucket_hash: str, now: datetime) -> None:
        attempt_id = self._state.next_attempt_id
        self._state.next_attempt_id += 1
        self._state.attempts.append((attempt_id, bucket_hash, now))

    async def try_record_attempt(
        self,
        *,
        bucket_hash: str,
        now: datetime,
        limit: int,
        window_seconds: int,
    ) -> bool:
        cutoff = now - timedelta(seconds=window_seconds)
        count = sum(
            1
            for _, bucket, occurred_at in self._state.attempts
            if bucket == bucket_hash and occurred_at > cutoff
        )
        if count >= limit:
            return False
        attempt_id = self._state.next_attempt_id
        self._state.next_attempt_id += 1
        self._state.attempts.append((attempt_id, bucket_hash, now))
        return True

    async def prune_attempts(self, *, now: datetime, window_seconds: int) -> int:
        cutoff = now - timedelta(seconds=window_seconds)
        kept = [attempt for attempt in self._state.attempts if attempt[2] > cutoff]
        removed = len(self._state.attempts) - len(kept)
        self._state.attempts = kept
        return removed


class MemoryChallengeCredentialStore:
    """Process-local contract store; rolls back snapshots on exceptions."""

    def __init__(self) -> None:
        self._state = _MemoryState()
        self._lock = asyncio.Lock()

    async def seed_owner(self, owner_id: UUID) -> None:
        """Register an owner to mirror the Postgres foreign-key requirement."""
        async with self._lock:
            self._state.owner_ids.add(owner_id)

    @asynccontextmanager
    async def transaction(
        self,
    ) -> AsyncGenerator[MemoryChallengeCredentialOps]:
        async with self._lock:
            snapshot = deepcopy(self._state)
            try:
                yield MemoryChallengeCredentialOps(self._state)
            except BaseException:
                self._state = snapshot
                raise
