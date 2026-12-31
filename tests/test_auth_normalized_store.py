"""Composite normalized auth store tests (#467/#468/#469/#470)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_credentials import (
    NewChallenge,
    NewPasskeyCredential,
    NewRecoveryCode,
)
from pda_persistence.auth_devices import (
    AuthAuditRecord,
    NewDevice,
    NewDeviceKey,
)
from pda_persistence.auth_proof import hash_jti
from pda_persistence.auth_sessions import NewSession, NewSessionToken
from pda_persistence.auth_store import (
    MemoryNormalizedAuthStore,
    NormalizedAuthStoreProtocol,
    PostgresNormalizedAuthStore,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.schema import auth_audit

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
ORIGIN = "https://companion.example.test"


@dataclass
class Backend:
    kind: str
    store: NormalizedAuthStoreProtocol
    memory: MemoryNormalizedAuthStore | None = None
    sessions: async_sessionmaker[AsyncSession] | None = None


@pytest.fixture(params=["memory", "postgres"])
def backend_kind(request: pytest.FixtureRequest) -> tuple[str, str | None]:
    if request.param == "memory":
        return "memory", None
    return "postgres", request.getfixturevalue("postgres_dsn")


@asynccontextmanager
async def _open_backend(kind: str, dsn: str | None) -> AsyncGenerator[Backend]:
    if kind == "memory":
        memory = MemoryNormalizedAuthStore()
        yield Backend(kind=kind, store=memory, memory=memory)
        return
    assert dsn is not None
    await apply_migrations(dsn)
    engine = create_engine(
        dsn,
        pool_size=4,
        pool_timeout=5.0,
        command_timeout=5.0,
    )
    try:
        sessions = create_sessionmaker(engine)
        yield Backend(
            kind=kind,
            store=PostgresNormalizedAuthStore(sessions),
            sessions=sessions,
        )
    finally:
        await engine.dispose()


def _device(
    owner_id: UUID,
    device_id: UUID,
    *,
    name: str = "Synthetic Phone",
    created_at: datetime = NOW,
) -> NewDevice:
    return NewDevice(
        id=device_id,
        owner_id=owner_id,
        name=name,
        client_type="browser",
        created_at=created_at,
        trust_state="trusted",
        trust_established_at=created_at,
        trust_expires_at=created_at + timedelta(days=30),
        capabilities={"pwa": True},
    )


def _device_key(
    device_id: UUID,
    key_pk: UUID,
    key_id: str,
    *,
    created_at: datetime = NOW,
) -> NewDeviceKey:
    return NewDeviceKey(
        id=key_pk,
        device_id=device_id,
        key_id=key_id,
        public_key_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y"},
        created_at=created_at,
    )


def _credential(
    owner_id: UUID,
    *,
    credential_id: str,
    created_at: datetime = NOW,
) -> NewPasskeyCredential:
    return NewPasskeyCredential(
        owner_id=owner_id,
        credential_id=credential_id,
        public_key=b"pk",
        created_at=created_at,
    )


def _challenge(
    *,
    challenge_hash: str,
    device_id: UUID | None = None,
    session_id: UUID | None = None,
    created_at: datetime = NOW,
) -> NewChallenge:
    return NewChallenge(
        purpose="login",
        challenge_hash=challenge_hash,
        binding_type="origin",
        binding_id=ORIGIN,
        created_at=created_at,
        expires_at=created_at + timedelta(seconds=120),
        session_id=session_id,
        device_id=device_id,
        action_hash="action-hash",
        state={"ceremony": "login"},
    )


def _session(
    owner_id: UUID,
    *,
    session_id: UUID,
    device_id: UUID,
    credential_id: UUID,
    issued_at: datetime = NOW,
) -> NewSession:
    return NewSession(
        id=session_id,
        owner_id=owner_id,
        auth_method="passkey",
        issued_at=issued_at,
        last_activity_at=issued_at,
        absolute_expires_at=issued_at + timedelta(hours=1),
        device_id=device_id,
        initial_credential_id=credential_id,
        binding_level=1,
    )


def _token(label: str, *, issued_at: datetime = NOW) -> NewSessionToken:
    return NewSessionToken(
        id=uuid4(),
        token_hash=f"{label}-{uuid4()}",
        csrf_hash=f"csrf-{uuid4()}",
        issued_at=issued_at,
    )


def _audit(
    *,
    event: str,
    trace_id: UUID,
    owner_id: UUID,
    device_id: UUID | None = None,
    occurred_at: datetime = NOW,
) -> AuthAuditRecord:
    return AuthAuditRecord(
        event=event,
        outcome="ok",
        trace_id=trace_id,
        occurred_at=occurred_at,
        actor_id=owner_id,
        device_id=device_id,
        status_code=200,
    )


async def _load_audits(backend: Backend) -> list[AuthAuditRecord]:
    if backend.memory is not None:
        return backend.memory.audit_records
    assert backend.sessions is not None
    async with backend.sessions() as session:
        rows = (
            (
                await session.execute(
                    select(auth_audit)
                    .where(auth_audit.c.event != "auth.migrated")
                    .order_by(auth_audit.c.id)
                )
            )
            .mappings()
            .all()
        )
    return [
        AuthAuditRecord(
            event=row["event"],
            outcome=row["outcome"],
            trace_id=row["trace_id"],
            occurred_at=row["occurred_at"],
            actor_id=row["actor_id"],
            session_id=row["session_id"],
            target_id=row["target_id"],
            status_code=row["status_code"],
            error_code=row["error_code"],
            device_id=row["device_id"],
            credential_id=row["credential_id"],
            key_id=row["key_id"],
            assurance_level=row["assurance_level"],
            reason=row["reason"],
        )
        for row in rows
    ]


def test_single_transaction_commits_all_four_slices(
    backend_kind: tuple[str, str | None],
) -> None:
    asyncio.run(_commit_all(backend_kind))


async def _commit_all(backend_kind: tuple[str, str | None]) -> None:
    kind, dsn = backend_kind
    async with _open_backend(kind, dsn) as backend:
        store = backend.store
        owner_id = uuid4()
        device_id = uuid4()
        key_pk = uuid4()
        session_id = uuid4()
        challenge_hash = f"challenge-{uuid4()}"
        jti_hash = hash_jti(f"jti-{uuid4()}")
        trace_id = uuid4()
        credential = _credential(owner_id, credential_id=f"cred-{uuid4()}")
        session = _session(
            owner_id,
            session_id=session_id,
            device_id=device_id,
            credential_id=credential.id,
        )
        token = _token("initial")
        challenge = _challenge(
            challenge_hash=challenge_hash,
            device_id=device_id,
            session_id=session_id,
        )
        audit = _audit(
            event="auth.session.created",
            trace_id=trace_id,
            owner_id=owner_id,
            device_id=device_id,
        )

        async with store.transaction() as tx:
            assert await tx.devices.create_owner(owner_id, now=NOW) is True
            assert await tx.credentials.insert_credential(credential) is True
            await tx.devices.insert_device(_device(owner_id, device_id))
            assert (
                await tx.devices.insert_device_key(
                    _device_key(device_id, key_pk, "key-1")
                )
                is True
            )
            await tx.sessions.create_session(session=session, token=token)
            assert await tx.credentials.insert_challenge(challenge) is True
            assert (
                await tx.jti.record_jti(
                    jti_hash=jti_hash,
                    device_id=device_id,
                    now=NOW,
                )
                is True
            )
            await tx.append_audit(audit)

        async with store.transaction() as tx:
            owner = await tx.devices.get_owner()
            assert owner is not None
            assert owner.id == owner_id
            device = await tx.devices.get_device(device_id)
            assert device is not None
            assert device.owner_id == owner_id
            key = await tx.devices.get_device_key_by_key_id("key-1")
            assert key is not None
            assert key.id == key_pk

            stored_credential = await tx.credentials.get_credential_by_credential_id(
                credential.credential_id
            )
            assert stored_credential is not None
            assert stored_credential.id == credential.id

            found = await tx.get_challenge_by_hash(challenge_hash)
            assert found is not None
            assert found.purpose == "login"
            assert found.binding_type == "origin"
            assert found.binding_id == ORIGIN
            assert found.session_id == session_id
            assert found.device_id == device_id
            assert found.action_hash == "action-hash"
            assert found.state == {"ceremony": "login"}
            assert found.consumed_at is None
            assert await tx.get_challenge(challenge_hash) == found
            consumed = await tx.credentials.consume_challenge(
                challenge_hash=challenge_hash,
                purpose=found.purpose,
                binding_type=found.binding_type,
                binding_id=found.binding_id,
                session_id=found.session_id,
                device_id=found.device_id,
                action_hash=found.action_hash,
                now=NOW,
            )
            assert consumed is not None
            assert consumed.id == found.id
            assert consumed.consumed_at == NOW

            view = await tx.sessions.find_token(token.token_hash)
            assert view is not None
            assert view.session_id == session_id
            assert view.owner_id == owner_id
            record = await tx.sessions.lock_session(session_id)
            assert record is not None
            assert record.version == 1

            assert (
                await tx.jti.record_jti(
                    jti_hash=jti_hash,
                    device_id=device_id,
                    now=NOW,
                )
                is False
            )

        audits = await _load_audits(backend)
        assert len(audits) == 1
        assert audits[0].event == "auth.session.created"
        assert audits[0].trace_id == trace_id
        assert audits[0].device_id == device_id

        if backend.memory is not None:
            assert [item.id for item in backend.memory.list_raw_sessions()] == [
                session_id
            ]
            assert [item.token_hash for item in backend.memory.list_raw_tokens()] == [
                token.token_hash
            ]
            raw_challenges = backend.memory.list_raw_challenges()
            assert [item.challenge_hash for item in raw_challenges] == [challenge_hash]
            assert raw_challenges[0].consumed_at == NOW
            assert backend.memory.list_raw_recovery_codes() == []
            assert backend.memory.list_raw_setup_tokens() == []


def test_transaction_rolls_back_all_four_slices(
    backend_kind: tuple[str, str | None],
) -> None:
    asyncio.run(_rollback_all(backend_kind))


async def _rollback_all(backend_kind: tuple[str, str | None]) -> None:
    kind, dsn = backend_kind
    async with _open_backend(kind, dsn) as backend:
        store = backend.store
        owner_id = uuid4()
        device_id = uuid4()
        session_id = uuid4()
        baseline_key_pk = uuid4()
        baseline_challenge_hash = f"baseline-challenge-{uuid4()}"
        baseline_jti_hash = hash_jti(f"baseline-jti-{uuid4()}")
        baseline_trace_id = uuid4()
        baseline_credential = _credential(owner_id, credential_id=f"cred-{uuid4()}")
        baseline_session = _session(
            owner_id,
            session_id=session_id,
            device_id=device_id,
            credential_id=baseline_credential.id,
        )
        baseline_token = _token("baseline")
        baseline_audit = _audit(
            event="auth.baseline",
            trace_id=baseline_trace_id,
            owner_id=owner_id,
            device_id=device_id,
        )

        async with store.transaction() as tx:
            assert await tx.devices.create_owner(owner_id, now=NOW) is True
            assert await tx.credentials.insert_credential(baseline_credential) is True
            await tx.devices.insert_device(_device(owner_id, device_id))
            assert (
                await tx.devices.insert_device_key(
                    _device_key(device_id, baseline_key_pk, "baseline-key")
                )
                is True
            )
            await tx.sessions.create_session(
                session=baseline_session,
                token=baseline_token,
            )
            assert (
                await tx.credentials.insert_challenge(
                    _challenge(
                        challenge_hash=baseline_challenge_hash,
                        device_id=device_id,
                        session_id=session_id,
                    )
                )
                is True
            )
            assert (
                await tx.jti.record_jti(
                    jti_hash=baseline_jti_hash,
                    device_id=device_id,
                    now=NOW,
                )
                is True
            )
            await tx.append_audit(baseline_audit)

        rollback_device_id = uuid4()
        rollback_credential = _credential(owner_id, credential_id=f"rollback-{uuid4()}")
        rollback_challenge_hash = f"rollback-challenge-{uuid4()}"
        rollback_jti_hash = hash_jti(f"rollback-jti-{uuid4()}")
        rollback_token = _token("rollback", issued_at=NOW + timedelta(seconds=1))
        rollback_recovery = NewRecoveryCode(
            salt="rollback-salt",
            digest="rollback-digest",
            expires_at=NOW + timedelta(days=1),
        )
        rollback_audit = _audit(
            event="auth.rollback",
            trace_id=uuid4(),
            owner_id=owner_id,
            device_id=device_id,
            occurred_at=NOW + timedelta(seconds=1),
        )

        with pytest.raises(RuntimeError):
            async with store.transaction() as tx:
                await tx.devices.insert_device(
                    _device(owner_id, rollback_device_id, name="Rollback Device")
                )
                assert (
                    await tx.devices.insert_device_key(
                        _device_key(device_id, uuid4(), "rollback-key")
                    )
                    is True
                )
                assert (
                    await tx.devices.rename_device(
                        device_id,
                        name="Rollback Rename",
                        now=NOW + timedelta(seconds=1),
                    )
                    is True
                )
                await tx.append_audit(rollback_audit)
                await tx.devices.append_revocation(
                    entity_type="device",
                    entity_id=device_id,
                    reason="rollback",
                    actor="owner",
                    trace_id=uuid4(),
                    now=NOW + timedelta(seconds=1),
                )

                assert (
                    await tx.credentials.insert_credential(rollback_credential) is True
                )
                assert (
                    await tx.credentials.insert_challenge(
                        _challenge(
                            challenge_hash=rollback_challenge_hash,
                            device_id=device_id,
                            session_id=session_id,
                        )
                    )
                    is True
                )
                assert (
                    await tx.credentials.replace_recovery_codes(
                        owner_id,
                        records=[rollback_recovery],
                        now=NOW,
                    )
                    == 1
                )
                consumed = await tx.credentials.consume_challenge(
                    challenge_hash=baseline_challenge_hash,
                    purpose="login",
                    binding_type="origin",
                    binding_id=ORIGIN,
                    session_id=session_id,
                    device_id=device_id,
                    action_hash="action-hash",
                    now=NOW,
                )
                assert consumed is not None

                assert (
                    await tx.sessions.rotate_token(
                        session_id=session_id,
                        old_token_hash=baseline_token.token_hash,
                        new=rollback_token,
                        now=NOW + timedelta(seconds=1),
                        grace_expires_at=NOW + timedelta(seconds=61),
                    )
                    is True
                )
                assert (
                    await tx.sessions.record_proof(
                        session_id,
                        now=NOW + timedelta(seconds=5),
                        min_interval_seconds=0,
                    )
                    is True
                )

                assert (
                    await tx.jti.record_jti(
                        jti_hash=rollback_jti_hash,
                        device_id=device_id,
                        now=NOW + timedelta(seconds=1),
                    )
                    is True
                )
                raise RuntimeError("rollback")

        async with store.transaction() as tx:
            device = await tx.devices.get_device(device_id)
            assert device is not None
            assert device.name == "Synthetic Phone"
            assert device.version == 1
            assert await tx.devices.get_device(rollback_device_id) is None
            assert await tx.devices.get_device_key_by_key_id("rollback-key") is None
            assert await tx.devices.list_revocations() == []
            assert await tx.devices.get_revocation_high_water() == 0

            assert await tx.credentials.get_credential(rollback_credential.id) is None
            assert await tx.get_challenge_by_hash(rollback_challenge_hash) is None
            baseline_challenge = await tx.get_challenge_by_hash(baseline_challenge_hash)
            assert baseline_challenge is not None
            assert baseline_challenge.consumed_at is None
            assert (
                await tx.credentials.list_active_recovery_codes(owner_id, now=NOW) == []
            )

            assert await tx.sessions.find_token(rollback_token.token_hash) is None
            baseline_view = await tx.sessions.find_token(baseline_token.token_hash)
            assert baseline_view is not None
            assert baseline_view.retired_at is None
            assert baseline_view.grace_expires_at is None
            session_record = await tx.sessions.lock_session(session_id)
            assert session_record is not None
            assert session_record.version == 1
            assert session_record.last_proof_at is None

            assert (
                await tx.jti.record_jti(
                    jti_hash=rollback_jti_hash,
                    device_id=device_id,
                    now=NOW + timedelta(seconds=1),
                )
                is True
            )
            assert (
                await tx.jti.record_jti(
                    jti_hash=baseline_jti_hash,
                    device_id=device_id,
                    now=NOW,
                )
                is False
            )

        audits = await _load_audits(backend)
        assert [audit.event for audit in audits] == ["auth.baseline"]
        assert audits[0].trace_id == baseline_trace_id

        if backend.memory is not None:
            assert len(backend.memory.list_raw_sessions()) == 1
            assert len(backend.memory.list_raw_tokens()) == 1
            assert len(backend.memory.list_raw_challenges()) == 1
            assert backend.memory.list_raw_recovery_codes() == []


def test_device_owner_creation_is_visible_to_credentials_same_transaction(
    backend_kind: tuple[str, str | None],
) -> None:
    asyncio.run(_cross_slice_owner(backend_kind))


async def _cross_slice_owner(backend_kind: tuple[str, str | None]) -> None:
    kind, dsn = backend_kind
    async with _open_backend(kind, dsn) as backend:
        store = backend.store
        owner_id = uuid4()
        credential = _credential(owner_id, credential_id=f"cred-{uuid4()}")
        recovery = NewRecoveryCode(
            salt="salt",
            digest="digest",
            expires_at=NOW + timedelta(days=1),
        )
        async with store.transaction() as tx:
            assert (
                await tx.devices.create_owner(
                    owner_id,
                    now=NOW,
                    display_name="Synthetic Owner",
                )
                is True
            )
            assert await tx.credentials.insert_credential(credential) is True
            assert (
                await tx.credentials.replace_recovery_codes(
                    owner_id,
                    records=[recovery],
                    now=NOW,
                )
                == 1
            )
            assert (
                await tx.credentials.replace_setup_token(
                    token_hash=f"setup-{uuid4()}",
                    expires_at=NOW + timedelta(minutes=10),
                    now=NOW,
                )
                is False
            )

        async with store.transaction() as tx:
            owner = await tx.devices.get_owner()
            assert owner is not None
            assert owner.id == owner_id
            assert owner.display_name == "Synthetic Owner"
            stored = await tx.credentials.get_credential(credential.id)
            assert stored is not None
            assert stored.owner_id == owner_id
            codes = await tx.credentials.list_active_recovery_codes(owner_id, now=NOW)
            assert [code.id for code in codes] == [recovery.id]

        if backend.memory is not None:
            raw_codes = backend.memory.list_raw_recovery_codes()
            assert [code.id for code in raw_codes] == [recovery.id]


def test_memory_store_unavailable_is_fail_closed() -> None:
    asyncio.run(_memory_unavailable())


async def _memory_unavailable() -> None:
    store = MemoryNormalizedAuthStore()
    store.available = False
    with pytest.raises(AuthUnavailable):
        async with store.transaction() as tx:
            await tx.sessions.list_sessions(uuid4())

    store.available = True
    async with store.transaction() as tx:
        assert await tx.sessions.list_sessions(uuid4()) == []


def test_memory_seed_owner_and_raw_setup_token_snapshot() -> None:
    asyncio.run(_memory_seed_owner())


async def _memory_seed_owner() -> None:
    store = MemoryNormalizedAuthStore()
    owner_id = uuid4()
    await store.seed_owner(owner_id, now=NOW)
    async with store.transaction() as tx:
        owner = await tx.devices.get_owner()
        assert owner is not None
        assert owner.id == owner_id
        assert owner.created_at == NOW
        assert (
            await tx.credentials.insert_credential(
                _credential(owner_id, credential_id=f"seed-{uuid4()}")
            )
            is True
        )

    fresh = MemoryNormalizedAuthStore()
    async with fresh.transaction() as tx:
        assert (
            await tx.credentials.replace_setup_token(
                token_hash="setup-raw",
                expires_at=NOW + timedelta(minutes=10),
                now=NOW,
            )
            is True
        )
    assert [token.token_hash for token in fresh.list_raw_setup_tokens()] == [
        "setup-raw"
    ]


def test_postgres_store_is_fail_closed_when_unavailable() -> None:
    asyncio.run(_postgres_unavailable())


async def _postgres_unavailable() -> None:
    engine = create_engine(
        "postgresql://postgres@127.0.0.1:1/postgres?sslmode=disable",
        pool_size=1,
        pool_timeout=0.5,
        command_timeout=0.5,
    )
    try:
        store = PostgresNormalizedAuthStore(create_sessionmaker(engine))
        with pytest.raises(AuthUnavailable):
            async with store.transaction() as tx:
                await tx.sessions.list_sessions(uuid4())
    finally:
        await engine.dispose()
