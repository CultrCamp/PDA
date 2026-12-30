"""Contract and concurrency tests for normalized auth credential operations (#465)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid4

import pytest
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_credentials import (
    ChallengeCredentialStoreOperations,
    ChallengeRecord,
    MemoryChallengeCredentialOps,
    MemoryChallengeCredentialStore,
    NewChallenge,
    NewPasskeyCredential,
    NewRecoveryCode,
    PostgresChallengeCredentialStore,
)
from pda_persistence.db import create_engine, create_sessionmaker, session_scope
from pda_persistence.schema import auth_session, device, owner

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)


class TransactionalStore(Protocol):
    def transaction(
        self,
    ) -> AbstractAsyncContextManager[ChallengeCredentialStoreOperations]: ...


@dataclass
class Harness:
    store: TransactionalStore
    sessions: async_sessionmaker[AsyncSession] | None = None

    @asynccontextmanager
    async def transaction(
        self,
    ) -> AsyncGenerator[ChallengeCredentialStoreOperations]:
        async with self.store.transaction() as ops:
            yield ops

    async def seed_owner(self, owner_id: UUID) -> None:
        if self.sessions is None:
            assert isinstance(self.store, MemoryChallengeCredentialStore)
            await self.store.seed_owner(owner_id)
            return
        async with session_scope(self.sessions) as session, session.begin():
            await session.execute(insert(owner).values(id=owner_id))

    async def seed_device(self, owner_id: UUID, device_id: UUID) -> None:
        if self.sessions is None:
            return
        async with session_scope(self.sessions) as session, session.begin():
            await session.execute(
                insert(device).values(
                    id=device_id,
                    owner_id=owner_id,
                    name="Browser",
                    client_type="browser",
                )
            )

    async def seed_session(
        self,
        *,
        owner_id: UUID,
        session_id: UUID,
        device_id: UUID,
        credential_id: UUID | None = None,
    ) -> None:
        if self.sessions is None:
            return
        async with session_scope(self.sessions) as session, session.begin():
            await session.execute(
                insert(auth_session).values(
                    id=session_id,
                    owner_id=owner_id,
                    device_id=device_id,
                    initial_credential_id=credential_id,
                    auth_method="passkey",
                    binding_level=1,
                    issued_at=NOW,
                    last_activity_at=NOW,
                    absolute_expires_at=NOW + timedelta(hours=1),
                )
            )


@dataclass
class Backend:
    kind: str
    dsn: str | None = None


@pytest.fixture(params=["memory", "postgres"])
def backend(request: pytest.FixtureRequest) -> Backend:
    if request.param == "memory":
        return Backend("memory")
    dsn = request.getfixturevalue("postgres_dsn")
    asyncio.run(apply_migrations(dsn))
    return Backend("postgres", dsn)


@asynccontextmanager
async def open_harness(
    backend: Backend, *, pool_size: int = 8
) -> AsyncGenerator[Harness]:
    if backend.kind == "memory":
        yield Harness(MemoryChallengeCredentialStore())
        return
    assert backend.dsn is not None
    engine = create_engine(
        backend.dsn,
        pool_size=pool_size,
        pool_timeout=10.0,
        command_timeout=10.0,
    )
    try:
        sessions = create_sessionmaker(engine)
        yield Harness(PostgresChallengeCredentialStore(sessions), sessions)
    finally:
        await engine.dispose()


@asynccontextmanager
async def postgres_harness(dsn: str, *, pool_size: int = 8) -> AsyncGenerator[Harness]:
    await apply_migrations(dsn)
    engine = create_engine(
        dsn,
        pool_size=pool_size,
        pool_timeout=10.0,
        command_timeout=10.0,
    )
    try:
        sessions = create_sessionmaker(engine)
        yield Harness(PostgresChallengeCredentialStore(sessions), sessions)
    finally:
        await engine.dispose()


def run(backend: Backend, body: Callable[[Harness], Awaitable[None]]) -> None:
    async def execute() -> None:
        async with open_harness(backend) as harness:
            await body(harness)

    asyncio.run(execute())


@dataclass(frozen=True)
class ChallengeAttempt:
    challenge_hash: str = "challenge-hash"
    purpose: str = "login"
    binding_type: str = "origin"
    binding_id: str = "https://companion.example.test"
    session_id: UUID | None = None
    device_id: UUID | None = None
    action_hash: str | None = "action-hash"
    now: datetime = NOW


async def consume_challenge(
    ops: ChallengeCredentialStoreOperations, attempt: ChallengeAttempt
) -> ChallengeRecord | None:
    return await ops.consume_challenge(
        challenge_hash=attempt.challenge_hash,
        purpose=attempt.purpose,
        binding_type=attempt.binding_type,
        binding_id=attempt.binding_id,
        session_id=attempt.session_id,
        device_id=attempt.device_id,
        action_hash=attempt.action_hash,
        now=attempt.now,
    )


def test_challenge_contract(backend: Backend) -> None:
    async def body(h: Harness) -> None:
        owner_id, device_id, session_id = uuid4(), uuid4(), uuid4()
        await h.seed_owner(owner_id)
        await h.seed_device(owner_id, device_id)
        await h.seed_session(
            owner_id=owner_id, session_id=session_id, device_id=device_id
        )
        challenge_hash = "challenge-hash"
        new = NewChallenge(
            purpose="login",
            challenge_hash=challenge_hash,
            binding_type="origin",
            binding_id="https://companion.example.test",
            created_at=NOW,
            expires_at=NOW + timedelta(seconds=120),
            session_id=session_id,
            device_id=device_id,
            action_hash="action-hash",
            state={"ceremony": "state"},
        )
        async with h.transaction() as ops:
            assert await ops.insert_challenge(new) is True
            assert (
                await ops.insert_challenge(replace(new, id=uuid4(), state={})) is False
            )
            assert await ops.count_active_challenges(now=NOW) == 1
            assert (
                await ops.count_active_challenges(now=NOW, session_id=session_id) == 1
            )
            assert await ops.count_active_challenges(now=NOW, device_id=device_id) == 1
            assert await ops.count_active_challenges(now=NOW, session_id=uuid4()) == 0
            assert (
                await ops.count_active_challenges(now=NOW + timedelta(seconds=120)) == 0
            )

        common = ChallengeAttempt(
            challenge_hash=challenge_hash,
            session_id=session_id,
            device_id=device_id,
        )
        mismatches = (
            replace(common, purpose="register"),
            replace(common, binding_type="session"),
            replace(common, binding_id="https://other.example.test"),
            replace(common, session_id=None),
            replace(common, device_id=None),
            replace(common, action_hash=None),
        )
        for mismatch in mismatches:
            async with h.transaction() as ops:
                assert await consume_challenge(ops, mismatch) is None
        async with h.transaction() as ops:
            assert (
                await consume_challenge(
                    ops, replace(common, now=NOW + timedelta(seconds=120))
                )
                is None
            )
        async with h.transaction() as ops:
            consumed = await consume_challenge(ops, common)
            assert consumed is not None
            assert consumed.id == new.id
            assert consumed.consumed_at == NOW
            assert consumed.state == {"ceremony": "state"}
        async with h.transaction() as ops:
            assert await consume_challenge(ops, common) is None
            assert await ops.count_active_challenges(now=NOW) == 0

        other_device, other_session = uuid4(), uuid4()
        await h.seed_device(owner_id, other_device)
        await h.seed_session(
            owner_id=owner_id,
            session_id=other_session,
            device_id=other_device,
        )
        credential_id = uuid4()
        async with h.transaction() as ops:
            assert (
                await ops.insert_challenge(
                    NewChallenge(
                        purpose="reauth",
                        challenge_hash="invalidate-session",
                        binding_type="origin",
                        binding_id="https://companion.example.test",
                        created_at=NOW,
                        expires_at=NOW + timedelta(seconds=120),
                        session_id=session_id,
                        device_id=device_id,
                    )
                )
                is True
            )
            assert (
                await ops.insert_challenge(
                    NewChallenge(
                        purpose="reauth",
                        challenge_hash="invalidate-device",
                        binding_type="origin",
                        binding_id="https://companion.example.test",
                        created_at=NOW,
                        expires_at=NOW + timedelta(seconds=120),
                        session_id=other_session,
                        device_id=other_device,
                    )
                )
                is True
            )
            assert (
                await ops.insert_challenge(
                    NewChallenge(
                        purpose="reauth",
                        challenge_hash="invalidate-credential",
                        binding_type="credential",
                        binding_id=str(credential_id),
                        created_at=NOW,
                        expires_at=NOW + timedelta(seconds=120),
                    )
                )
                is True
            )
            assert await ops.invalidate_challenges(now=NOW) == 0
            assert await ops.invalidate_challenges(now=NOW, session_id=session_id) == 1
            assert await ops.count_active_challenges(now=NOW) == 2
            assert await ops.invalidate_challenges(now=NOW, device_id=other_device) == 1
            assert await ops.count_active_challenges(now=NOW) == 1
            assert (
                await ops.invalidate_challenges(now=NOW, credential_id=credential_id)
                == 1
            )
            assert await ops.count_active_challenges(now=NOW) == 0

            for index in range(2):
                assert (
                    await ops.insert_challenge(
                        NewChallenge(
                            purpose="login",
                            challenge_hash=f"invalidate-all-{index}",
                            binding_type="origin",
                            binding_id="https://companion.example.test",
                            created_at=NOW,
                            expires_at=NOW + timedelta(seconds=120),
                        )
                    )
                    is True
                )
            assert await ops.invalidate_challenges(now=NOW, all_challenges=True) == 2
            assert await ops.count_active_challenges(now=NOW) == 0

        class Boom(RuntimeError):
            pass

        with pytest.raises(Boom):
            async with h.transaction() as ops:
                assert (
                    await ops.insert_challenge(
                        NewChallenge(
                            purpose="login",
                            challenge_hash="rolled-back",
                            binding_type="origin",
                            binding_id="https://companion.example.test",
                            created_at=NOW,
                            expires_at=NOW + timedelta(seconds=120),
                        )
                    )
                    is True
                )
                raise Boom
        async with h.transaction() as ops:
            assert await ops.count_active_challenges(now=NOW) == 0
            assert (
                await consume_challenge(
                    ops,
                    ChallengeAttempt(
                        challenge_hash="rolled-back",
                        action_hash=None,
                    ),
                )
                is None
            )

    run(backend, body)


def test_credential_contract(backend: Backend) -> None:
    async def body(h: Harness) -> None:
        owner_id = uuid4()
        await h.seed_owner(owner_id)
        first = NewPasskeyCredential(
            owner_id=owner_id,
            credential_id="cred-1",
            public_key=b"pk-1",
            created_at=NOW,
            aaguid=uuid4(),
            transports=["usb", "nfc"],
            sign_count=0,
            flags=1,
            backup_eligible=True,
            backup_state=False,
            label="Laptop",
        )
        second = NewPasskeyCredential(
            owner_id=owner_id,
            credential_id="cred-2",
            public_key=b"pk-2",
            created_at=NOW + timedelta(seconds=1),
            sign_count=5,
            flags=3,
            label="Phone",
        )
        async with h.transaction() as ops:
            assert await ops.insert_credential(first) is True
            assert await ops.insert_credential(replace(first, id=uuid4())) is False
            assert await ops.insert_credential(second) is True
        async with h.transaction() as ops:
            by_credential_id = await ops.get_credential_by_credential_id("cred-1")
            assert by_credential_id is not None
            assert by_credential_id.id == first.id
            assert by_credential_id.owner_id == owner_id
            assert by_credential_id.credential_id == "cred-1"
            assert by_credential_id.public_key == b"pk-1"
            assert by_credential_id.aaguid == first.aaguid
            assert by_credential_id.transports == ["usb", "nfc"]
            assert by_credential_id.sign_count == 0
            assert by_credential_id.flags == 1
            assert by_credential_id.backup_eligible is True
            assert by_credential_id.backup_state is False
            assert by_credential_id.label == "Laptop"
            assert by_credential_id.created_at == NOW
            assert by_credential_id.last_used_at is None
            assert by_credential_id.revoked_at is None
            assert by_credential_id.revoked_reason is None
            assert await ops.get_credential_by_credential_id("missing") is None
            assert await ops.get_credential(first.id) == by_credential_id
            assert await ops.get_credential(uuid4()) is None
            listed = await ops.list_credentials(owner_id)
            assert [record.id for record in listed] == [first.id, second.id]
            assert len(await ops.list_credentials(owner_id, active_only=True)) == 2
            assert await ops.list_credentials(uuid4()) == []

        later = NOW + timedelta(minutes=1)
        async with h.transaction() as ops:
            assert (
                await ops.update_credential_assertion(
                    second.id,
                    sign_count=6,
                    flags=5,
                    backup_eligible=True,
                    backup_state=True,
                    last_used_at=later,
                    now=later,
                )
                is True
            )
            for rejected_count in (6, 4, 0):
                assert (
                    await ops.update_credential_assertion(
                        second.id,
                        sign_count=rejected_count,
                        flags=7,
                        backup_eligible=None,
                        backup_state=None,
                        last_used_at=later,
                        now=later,
                    )
                    is False
                )
            assert (
                await ops.update_credential_assertion(
                    first.id,
                    sign_count=0,
                    flags=2,
                    backup_eligible=None,
                    backup_state=None,
                    last_used_at=later,
                    now=later,
                )
                is True
            )
            assert (
                await ops.update_credential_assertion(
                    uuid4(),
                    sign_count=1,
                    flags=0,
                    backup_eligible=None,
                    backup_state=None,
                    last_used_at=later,
                    now=later,
                )
                is False
            )
        async with h.transaction() as ops:
            updated = await ops.get_credential(second.id)
            assert updated is not None
            assert updated.sign_count == 6
            assert updated.flags == 5
            assert updated.backup_eligible is True
            assert updated.backup_state is True
            assert updated.last_used_at == later
            updated_first = await ops.get_credential(first.id)
            assert updated_first is not None
            assert updated_first.sign_count == 0
            assert updated_first.flags == 2
            assert updated_first.last_used_at == later

        async with h.transaction() as ops:
            assert (
                await ops.revoke_credential(uuid4(), reason="lost", now=later)
                == "not_found"
            )
            assert (
                await ops.revoke_credential(first.id, reason="lost", now=later)
                == "revoked"
            )
            assert (
                await ops.revoke_credential(first.id, reason="lost", now=later)
                == "already_revoked"
            )
            assert (
                await ops.revoke_credential(second.id, reason="lost", now=later)
                == "last_active"
            )
            assert (
                await ops.update_credential_assertion(
                    first.id,
                    sign_count=1,
                    flags=0,
                    backup_eligible=None,
                    backup_state=None,
                    last_used_at=later,
                    now=later,
                )
                is False
            )
            assert (
                await ops.revoke_credential(
                    second.id,
                    reason="lost",
                    now=later,
                    allow_last_active=True,
                )
                == "revoked"
            )
        async with h.transaction() as ops:
            assert await ops.list_credentials(owner_id, active_only=True) == []
            all_records = await ops.list_credentials(owner_id)
            assert len(all_records) == 2
            assert all(record.revoked_at == later for record in all_records)
            assert all(record.revoked_reason == "lost" for record in all_records)

        third = NewPasskeyCredential(
            owner_id=owner_id,
            credential_id="cred-3",
            public_key=b"pk-3",
            created_at=NOW + timedelta(seconds=2),
        )
        fourth = NewPasskeyCredential(
            owner_id=owner_id,
            credential_id="cred-4",
            public_key=b"pk-4",
            created_at=NOW + timedelta(seconds=3),
        )
        async with h.transaction() as ops:
            assert await ops.insert_credential(third) is True
            assert await ops.insert_credential(fourth) is True
        async with h.transaction() as ops:
            revoked = await ops.revoke_all_credentials(
                owner_id, reason="recovery", now=later
            )
            assert set(revoked) == {third.id, fourth.id}
            assert (
                await ops.revoke_all_credentials(owner_id, reason="recovery", now=later)
                == []
            )
        async with h.transaction() as ops:
            for credential_id in (third.id, fourth.id):
                record = await ops.get_credential(credential_id)
                assert record is not None
                assert record.revoked_at == later
                assert record.revoked_reason == "recovery"

    run(backend, body)


def test_unregistered_owner_is_rejected_for_credentials_and_recovery(
    backend: Backend,
) -> None:
    async def body(h: Harness) -> None:
        missing_owner = uuid4()
        credential = NewPasskeyCredential(
            owner_id=missing_owner,
            credential_id="unregistered-owner-credential",
            public_key=b"pk",
            created_at=NOW,
        )
        code = NewRecoveryCode(
            salt="salt",
            digest="digest",
            expires_at=NOW + timedelta(days=1),
        )
        with pytest.raises(AuthUnavailable):
            async with h.transaction() as ops:
                await ops.insert_credential(credential)
        with pytest.raises(AuthUnavailable):
            async with h.transaction() as ops:
                await ops.replace_recovery_codes(missing_owner, records=[code], now=NOW)
        async with h.transaction() as ops:
            assert await ops.list_credentials(missing_owner) == []
            assert await ops.list_active_recovery_codes(missing_owner, now=NOW) == []

    run(backend, body)


def test_recovery_code_contract(backend: Backend) -> None:
    async def body(h: Harness) -> None:
        owner_id = uuid4()
        await h.seed_owner(owner_id)
        expires = NOW + timedelta(days=1)
        codes = [
            NewRecoveryCode(
                salt=f"salt-{index}",
                digest=f"digest-{index}",
                expires_at=expires,
            )
            for index in range(3)
        ]
        async with h.transaction() as ops:
            assert await ops.list_active_recovery_codes(owner_id, now=NOW) == []
            assert (
                await ops.replace_recovery_codes(owner_id, records=codes, now=NOW) == 1
            )
        async with h.transaction() as ops:
            active = await ops.list_active_recovery_codes(owner_id, now=NOW)
            assert len(active) == 3
            assert {record.id for record in active} == {code.id for code in codes}
            assert all(
                record.generation == 1
                and record.owner_id == owner_id
                and record.created_at == NOW
                and record.expires_at == expires
                and record.used_at is None
                and record.revoked_at is None
                for record in active
            )
            assert {record.salt for record in active} == {
                "salt-0",
                "salt-1",
                "salt-2",
            }
            assert {record.digest for record in active} == {
                "digest-0",
                "digest-1",
                "digest-2",
            }
            assert await ops.consume_recovery_code(uuid4(), now=NOW) is False
            assert await ops.consume_recovery_code(codes[0].id, now=NOW) is True
            assert await ops.consume_recovery_code(codes[0].id, now=NOW) is False
            assert await ops.consume_recovery_code(codes[1].id, now=expires) is False
            active = await ops.list_active_recovery_codes(owner_id, now=NOW)
            assert {record.id for record in active} == {
                codes[1].id,
                codes[2].id,
            }

            replacement = [
                NewRecoveryCode(
                    salt="new-salt",
                    digest="new-digest",
                    expires_at=expires + timedelta(days=1),
                )
            ]
            next_now = NOW + timedelta(minutes=1)
            assert (
                await ops.replace_recovery_codes(
                    owner_id, records=replacement, now=next_now
                )
                == 2
            )
            active = await ops.list_active_recovery_codes(owner_id, now=next_now)
            assert [record.id for record in active] == [replacement[0].id]
            assert active[0].generation == 2
            assert active[0].created_at == next_now
            assert await ops.consume_recovery_code(codes[1].id, now=NOW) is False
            assert await ops.consume_recovery_code(codes[2].id, now=NOW) is False

            revoke_now = NOW + timedelta(minutes=2)
            assert await ops.revoke_recovery_codes(owner_id, now=revoke_now) == 1
            assert await ops.list_active_recovery_codes(owner_id, now=revoke_now) == []
            assert (
                await ops.consume_recovery_code(replacement[0].id, now=revoke_now)
                is False
            )
            final_now = NOW + timedelta(minutes=3)
            assert (
                await ops.replace_recovery_codes(owner_id, records=[], now=final_now)
                == 3
            )
            assert await ops.revoke_recovery_codes(owner_id, now=final_now) == 0

    run(backend, body)


def test_setup_token_and_rate_limit_contract(backend: Backend) -> None:
    async def body(h: Harness) -> None:
        first_hash = "setup-hash-1"
        second_hash = "setup-hash-2"
        expires = NOW + timedelta(minutes=10)
        async with h.transaction() as ops:
            assert await ops.get_setup_token(first_hash) is None
            assert (
                await ops.replace_setup_token(
                    token_hash=first_hash, expires_at=expires, now=NOW
                )
                is True
            )
        async with h.transaction() as ops:
            record = await ops.get_setup_token(first_hash)
            assert record is not None
            assert record.expires_at == expires
            assert record.consumed_at is None
            replace_now = NOW + timedelta(seconds=5)
            assert (
                await ops.replace_setup_token(
                    token_hash=second_hash,
                    expires_at=expires,
                    now=replace_now,
                )
                is True
            )
        async with h.transaction() as ops:
            old = await ops.get_setup_token(first_hash)
            assert old is not None
            assert old.consumed_at == NOW + timedelta(seconds=5)
            assert (
                await ops.consume_setup_token(
                    first_hash, now=NOW + timedelta(seconds=6)
                )
                is False
            )
            assert await ops.consume_setup_token(second_hash, now=expires) is False
            assert (
                await ops.consume_setup_token(
                    second_hash, now=NOW + timedelta(seconds=6)
                )
                is True
            )
            assert (
                await ops.consume_setup_token(
                    second_hash, now=NOW + timedelta(seconds=6)
                )
                is False
            )
            consumed = await ops.get_setup_token(second_hash)
            assert consumed is not None
            assert consumed.consumed_at == NOW + timedelta(seconds=6)

        third_hash = "setup-hash-3"
        async with h.transaction() as ops:
            assert (
                await ops.replace_setup_token(
                    token_hash=third_hash,
                    expires_at=expires,
                    now=NOW + timedelta(seconds=7),
                )
                is True
            )
            assert (
                await ops.invalidate_setup_tokens(now=NOW + timedelta(seconds=8)) == 1
            )
            assert (
                await ops.invalidate_setup_tokens(now=NOW + timedelta(seconds=8)) == 0
            )
            assert (
                await ops.consume_setup_token(
                    third_hash, now=NOW + timedelta(seconds=9)
                )
                is False
            )

        async with h.transaction() as ops:
            assert (
                await ops.replace_setup_token(
                    token_hash="setup-hash-4",
                    expires_at=expires,
                    now=NOW + timedelta(seconds=10),
                )
                is True
            )
        owner_id = uuid4()
        await h.seed_owner(owner_id)
        async with h.transaction() as ops:
            assert (
                await ops.insert_credential(
                    NewPasskeyCredential(
                        owner_id=owner_id,
                        credential_id="setup-owner-credential",
                        public_key=b"pk",
                        created_at=NOW,
                    )
                )
                is True
            )
        async with h.transaction() as ops:
            assert (
                await ops.replace_setup_token(
                    token_hash="setup-hash-5",
                    expires_at=expires,
                    now=NOW + timedelta(seconds=11),
                )
                is False
            )
        async with h.transaction() as ops:
            token = await ops.get_setup_token("setup-hash-4")
            assert token is not None
            assert token.consumed_at is None
            assert await ops.get_setup_token("setup-hash-5") is None

        bucket = "bucket-1"
        async with h.transaction() as ops:
            assert (
                await ops.try_record_attempt(
                    bucket_hash=bucket, now=NOW, limit=2, window_seconds=60
                )
                is True
            )
            assert (
                await ops.try_record_attempt(
                    bucket_hash=bucket, now=NOW, limit=2, window_seconds=60
                )
                is True
            )
            assert (
                await ops.try_record_attempt(
                    bucket_hash=bucket, now=NOW, limit=2, window_seconds=60
                )
                is False
            )
            assert (
                await ops.try_record_attempt(
                    bucket_hash="bucket-2",
                    now=NOW,
                    limit=1,
                    window_seconds=60,
                )
                is True
            )
            assert (
                await ops.try_record_attempt(
                    bucket_hash="bucket-boundary",
                    now=NOW,
                    limit=1,
                    window_seconds=60,
                )
                is True
            )
            assert (
                await ops.try_record_attempt(
                    bucket_hash="bucket-boundary",
                    now=NOW + timedelta(seconds=59),
                    limit=1,
                    window_seconds=60,
                )
                is False
            )
            assert (
                await ops.try_record_attempt(
                    bucket_hash="bucket-boundary",
                    now=NOW + timedelta(seconds=60),
                    limit=1,
                    window_seconds=60,
                )
                is True
            )
            assert (
                await ops.try_record_attempt(
                    bucket_hash="bucket-zero",
                    now=NOW,
                    limit=0,
                    window_seconds=60,
                )
                is False
            )
            assert (
                await ops.prune_attempts(
                    now=NOW + timedelta(seconds=61), window_seconds=60
                )
                == 4
            )
            assert (
                await ops.prune_attempts(
                    now=NOW + timedelta(seconds=61), window_seconds=60
                )
                == 0
            )
            assert (
                await ops.try_record_attempt(
                    bucket_hash=bucket,
                    now=NOW + timedelta(seconds=62),
                    limit=2,
                    window_seconds=60,
                )
                is True
            )
            assert (
                await ops.prune_attempts(
                    now=NOW + timedelta(seconds=120), window_seconds=60
                )
                == 1
            )
            assert (
                await ops.prune_attempts(
                    now=NOW + timedelta(seconds=123), window_seconds=60
                )
                == 1
            )

    run(backend, body)


def test_memory_ops_support_direct_operations() -> None:
    async def body() -> None:
        ops: ChallengeCredentialStoreOperations = MemoryChallengeCredentialOps()
        assert (
            await ops.try_record_attempt(
                bucket_hash="direct", now=NOW, limit=1, window_seconds=60
            )
            is True
        )
        assert (
            await ops.try_record_attempt(
                bucket_hash="direct", now=NOW, limit=1, window_seconds=60
            )
            is False
        )

    asyncio.run(body())


def test_rate_limit_is_fail_closed_when_database_is_unavailable() -> None:
    async def body() -> None:
        engine = create_engine(
            "postgresql://postgres@127.0.0.1:1/postgres?sslmode=disable",
            pool_size=1,
            pool_timeout=0.5,
            command_timeout=0.5,
        )
        try:
            store = PostgresChallengeCredentialStore(create_sessionmaker(engine))
            with pytest.raises(AuthUnavailable):
                async with store.transaction() as ops:
                    await ops.try_record_attempt(
                        bucket_hash="bucket",
                        now=NOW,
                        limit=5,
                        window_seconds=60,
                    )
        finally:
            await engine.dispose()

    asyncio.run(body())


def test_postgres_concurrent_consume_challenge_single_winner(
    postgres_dsn: str,
) -> None:
    async def body() -> None:
        async with postgres_harness(postgres_dsn) as h:
            owner_id, device_id, session_id = uuid4(), uuid4(), uuid4()
            await h.seed_owner(owner_id)
            await h.seed_device(owner_id, device_id)
            await h.seed_session(
                owner_id=owner_id, session_id=session_id, device_id=device_id
            )
            challenge_hash = "concurrent-challenge"
            async with h.transaction() as ops:
                assert (
                    await ops.insert_challenge(
                        NewChallenge(
                            purpose="login",
                            challenge_hash=challenge_hash,
                            binding_type="origin",
                            binding_id="https://companion.example.test",
                            created_at=NOW,
                            expires_at=NOW + timedelta(seconds=120),
                            session_id=session_id,
                            device_id=device_id,
                            action_hash="action",
                        )
                    )
                    is True
                )
            attempt = ChallengeAttempt(
                challenge_hash=challenge_hash,
                session_id=session_id,
                device_id=device_id,
                action_hash="action",
            )

            async def consume_once() -> ChallengeRecord | None:
                async with h.transaction() as ops:
                    return await consume_challenge(ops, attempt)

            results = await asyncio.gather(*(consume_once() for _ in range(6)))
            winners = [record for record in results if record is not None]
            assert len(winners) == 1
            assert winners[0].consumed_at == NOW
            async with h.transaction() as ops:
                assert await ops.count_active_challenges(now=NOW) == 0

    asyncio.run(body())


def test_postgres_concurrent_consume_recovery_code_single_winner(
    postgres_dsn: str,
) -> None:
    async def body() -> None:
        async with postgres_harness(postgres_dsn) as h:
            owner_id = uuid4()
            await h.seed_owner(owner_id)
            code = NewRecoveryCode(
                salt="salt",
                digest="digest",
                expires_at=NOW + timedelta(days=1),
            )
            async with h.transaction() as ops:
                assert (
                    await ops.replace_recovery_codes(owner_id, records=[code], now=NOW)
                    == 1
                )

            async def consume() -> bool:
                async with h.transaction() as ops:
                    return await ops.consume_recovery_code(code.id, now=NOW)

            results = await asyncio.gather(*(consume() for _ in range(6)))
            assert sum(1 for result in results if result) == 1
            async with h.transaction() as ops:
                assert await ops.list_active_recovery_codes(owner_id, now=NOW) == []

    asyncio.run(body())


def test_postgres_concurrent_consume_setup_token_single_winner(
    postgres_dsn: str,
) -> None:
    async def body() -> None:
        async with postgres_harness(postgres_dsn) as h:
            token_hash = "concurrent-setup-token"
            async with h.transaction() as ops:
                assert (
                    await ops.replace_setup_token(
                        token_hash=token_hash,
                        expires_at=NOW + timedelta(minutes=10),
                        now=NOW,
                    )
                    is True
                )

            async def consume() -> bool:
                async with h.transaction() as ops:
                    return await ops.consume_setup_token(token_hash, now=NOW)

            results = await asyncio.gather(*(consume() for _ in range(6)))
            assert sum(1 for result in results if result) == 1
            async with h.transaction() as ops:
                record = await ops.get_setup_token(token_hash)
                assert record is not None
                assert record.consumed_at == NOW

    asyncio.run(body())


def test_postgres_concurrent_rate_limit_never_exceeds_limit(
    postgres_dsn: str,
) -> None:
    async def body() -> None:
        async with postgres_harness(postgres_dsn) as h:
            bucket = "concurrent-bucket"
            limit = 4

            async def attempt() -> bool:
                async with h.transaction() as ops:
                    return await ops.try_record_attempt(
                        bucket_hash=bucket,
                        now=NOW,
                        limit=limit,
                        window_seconds=60,
                    )

            results = await asyncio.gather(*(attempt() for _ in range(8)))
            assert sum(1 for result in results if result) == limit
            async with h.transaction() as ops:
                assert (
                    await ops.prune_attempts(
                        now=NOW + timedelta(seconds=60), window_seconds=60
                    )
                    == limit
                )

    asyncio.run(body())
