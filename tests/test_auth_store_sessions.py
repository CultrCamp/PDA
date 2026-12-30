"""Session and token-family storage contract tests (issue #464)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_sessions import (
    AuthMethod,
    MemorySessionTokenStore,
    NewSession,
    NewSessionToken,
    PostgresSessionTokenStore,
    SessionRecord,
    TokenSessionView,
    is_token_valid_for_auth,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.schema import (
    auth_audit,
    auth_revocation,
    device,
    owner,
    passkey_credential,
)

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


@dataclass
class Backend:
    kind: str
    store: MemorySessionTokenStore | PostgresSessionTokenStore
    owner_id: UUID
    device_id: UUID
    other_device_id: UUID
    credential_id: UUID
    other_credential_id: UUID
    engine: AsyncEngine | None = None


def _new_session(
    owner_id: UUID,
    *,
    session_id: UUID | None = None,
    device_id: UUID | None = None,
    credential_id: UUID | None = None,
    issued_at: datetime = NOW,
    last_activity_at: datetime | None = None,
    absolute_expires_at: datetime | None = None,
    binding_level: int = 1,
    recovery: bool = False,
    auth_method: AuthMethod = "passkey",
) -> NewSession:
    return NewSession(
        id=session_id or uuid4(),
        owner_id=owner_id,
        auth_method=auth_method,
        issued_at=issued_at,
        last_activity_at=(issued_at if last_activity_at is None else last_activity_at),
        absolute_expires_at=(
            issued_at + timedelta(hours=1)
            if absolute_expires_at is None
            else absolute_expires_at
        ),
        device_id=device_id,
        initial_credential_id=credential_id,
        binding_level=binding_level,
        recovery=recovery,
    )


def _new_token(label: str, *, issued_at: datetime = NOW) -> NewSessionToken:
    return NewSessionToken(
        id=uuid4(),
        token_hash=f"{label}-{uuid4()}",
        csrf_hash=f"csrf-{uuid4()}",
        issued_at=issued_at,
    )


@asynccontextmanager
async def _open_backend(
    kind: str, dsn: str | None, *, pool_size: int = 8
) -> AsyncGenerator[Backend]:
    owner_id = uuid4()
    device_id = uuid4()
    other_device_id = uuid4()
    credential_id = uuid4()
    other_credential_id = uuid4()
    if kind == "memory":
        yield Backend(
            kind=kind,
            store=MemorySessionTokenStore(),
            owner_id=owner_id,
            device_id=device_id,
            other_device_id=other_device_id,
            credential_id=credential_id,
            other_credential_id=other_credential_id,
        )
        return
    assert dsn is not None
    await apply_migrations(dsn)
    engine = create_engine(
        dsn,
        pool_size=pool_size,
        pool_timeout=5.0,
        command_timeout=5.0,
    )
    try:
        async with engine.begin() as connection:
            await connection.execute(owner.insert().values(id=owner_id))
            await connection.execute(
                device.insert().values(
                    id=device_id,
                    owner_id=owner_id,
                    name="Synthetic Browser",
                    client_type="browser",
                )
            )
            await connection.execute(
                device.insert().values(
                    id=other_device_id,
                    owner_id=owner_id,
                    name="Synthetic Tablet",
                    client_type="browser",
                )
            )
            await connection.execute(
                passkey_credential.insert().values(
                    id=credential_id,
                    owner_id=owner_id,
                    credential_id=f"cred-{uuid4()}",
                    public_key=b"pk",
                )
            )
            await connection.execute(
                passkey_credential.insert().values(
                    id=other_credential_id,
                    owner_id=owner_id,
                    credential_id=f"cred-{uuid4()}",
                    public_key=b"pk",
                )
            )
        yield Backend(
            kind=kind,
            store=PostgresSessionTokenStore(create_sessionmaker(engine)),
            owner_id=owner_id,
            device_id=device_id,
            other_device_id=other_device_id,
            credential_id=credential_id,
            other_credential_id=other_credential_id,
            engine=engine,
        )
    finally:
        await engine.dispose()


@pytest.fixture(params=["memory", "postgres"])
def backend_kind(request: pytest.FixtureRequest) -> tuple[str, str | None]:
    if request.param == "memory":
        return "memory", None
    return "postgres", request.getfixturevalue("postgres_dsn")


def test_session_token_contract(backend_kind: tuple[str, str | None]) -> None:
    kind, dsn = backend_kind
    asyncio.run(_contract(kind, dsn))


async def _contract(kind: str, dsn: str | None) -> None:
    async with _open_backend(kind, dsn) as backend:
        await _exercise_contract(backend)


async def _exercise_contract(backend: Backend) -> None:
    store = backend.store
    owner_id = backend.owner_id
    device_id = backend.device_id
    other_device_id = backend.other_device_id
    credential_id = backend.credential_id
    other_credential_id = backend.other_credential_id

    session = _new_session(
        owner_id,
        device_id=device_id,
        credential_id=credential_id,
    )
    token = _new_token("initial")
    async with store.transaction() as ops:
        await ops.create_session(session=session, token=token)

    duplicate_session = _new_session(
        owner_id,
        device_id=device_id,
        credential_id=credential_id,
    )
    duplicate_token = NewSessionToken(
        id=uuid4(),
        token_hash=token.token_hash,
        csrf_hash="csrf-duplicate",
        issued_at=NOW,
    )
    with pytest.raises(IntegrityError):
        async with store.transaction() as ops:
            await ops.create_session(
                session=duplicate_session,
                token=duplicate_token,
            )

    async with store.transaction() as ops:
        view = await ops.find_token(token.token_hash)
        assert view is not None
        assert view.token_id == token.id
        assert view.session_id == session.id
        assert view.csrf_hash == token.csrf_hash
        assert view.token_issued_at == token.issued_at
        assert view.retired_at is None
        assert view.grace_expires_at is None
        assert view.token_revoked_at is None
        assert view.owner_id == owner_id
        assert view.device_id == device_id
        assert view.initial_credential_id == credential_id
        assert view.auth_method == "passkey"
        assert view.binding_level == 1
        assert view.issued_at == session.issued_at
        assert view.last_activity_at == session.last_activity_at
        assert view.last_proof_at is None
        assert view.last_verified_at is None
        assert view.absolute_expires_at == session.absolute_expires_at
        assert view.revoked_at is None
        assert view.revoked_reason is None
        assert view.recovery is False
        assert view.version == 1
        assert await ops.find_token("missing-token") is None
        assert await ops.lock_session(duplicate_session.id) is None
        record = await ops.lock_session(session.id)
        assert record is not None
        assert record.id == session.id
        assert record.owner_id == owner_id
        assert record.version == 1
    assert is_token_valid_for_auth(view, now=NOW, idle_seconds=60) == (True, False)

    verified_at = NOW + timedelta(seconds=1)
    verify_now = NOW + timedelta(seconds=2)
    async with store.transaction() as ops:
        assert (
            await ops.mark_verified(
                session.id,
                verified_at=verified_at,
                now=verify_now,
            )
            is True
        )
        assert (
            await ops.mark_verified(
                uuid4(),
                verified_at=verified_at,
                now=verify_now,
            )
            is False
        )
    async with store.transaction() as ops:
        record = await ops.lock_session(session.id)
        assert record is not None
        assert record.last_verified_at == verified_at
        assert record.version == 2

    async with store.transaction() as ops:
        assert (
            await ops.record_activity(
                session.id,
                now=NOW + timedelta(seconds=5),
                min_interval_seconds=10,
            )
            is False
        )
        assert (
            await ops.record_activity(
                session.id,
                now=NOW + timedelta(seconds=10),
                min_interval_seconds=10,
            )
            is True
        )
        assert (
            await ops.record_activity(
                session.id,
                now=NOW + timedelta(seconds=15),
                min_interval_seconds=10,
            )
            is False
        )
        assert (
            await ops.record_activity(
                session.id,
                now=NOW + timedelta(seconds=20),
                min_interval_seconds=10,
            )
            is True
        )
        assert (
            await ops.record_activity(
                uuid4(),
                now=NOW + timedelta(seconds=20),
                min_interval_seconds=10,
            )
            is False
        )
        record = await ops.lock_session(session.id)
        assert record is not None
        assert record.last_activity_at == NOW + timedelta(seconds=20)
        assert record.absolute_expires_at == session.absolute_expires_at
        assert record.version == 2
        assert (
            await ops.record_proof(
                session.id,
                now=NOW + timedelta(seconds=1),
                min_interval_seconds=10,
            )
            is True
        )
        assert (
            await ops.record_proof(
                session.id,
                now=NOW + timedelta(seconds=5),
                min_interval_seconds=10,
            )
            is False
        )
        assert (
            await ops.record_proof(
                session.id,
                now=NOW + timedelta(seconds=11),
                min_interval_seconds=10,
            )
            is True
        )
        assert (
            await ops.record_proof(
                uuid4(),
                now=NOW + timedelta(seconds=11),
                min_interval_seconds=10,
            )
            is False
        )
        record = await ops.lock_session(session.id)
        assert record is not None
        assert record.last_proof_at == NOW + timedelta(seconds=11)

    rotate_now = NOW + timedelta(seconds=30)
    grace_expires_at = rotate_now + timedelta(seconds=60)
    rotated_token = _new_token("rotated", issued_at=rotate_now)
    async with store.transaction() as ops:
        assert (
            await ops.rotate_token(
                session_id=session.id,
                old_token_hash=token.token_hash,
                new=rotated_token,
                now=rotate_now,
                grace_expires_at=grace_expires_at,
            )
            is True
        )
    async with store.transaction() as ops:
        old_view = await ops.find_token(token.token_hash)
        new_view = await ops.find_token(rotated_token.token_hash)
        record = await ops.lock_session(session.id)
        assert old_view is not None
        assert new_view is not None
        assert record is not None
        assert old_view.retired_at == rotate_now
        assert old_view.grace_expires_at == grace_expires_at
        assert old_view.token_revoked_at is None
        assert new_view.retired_at is None
        assert new_view.grace_expires_at is None
        assert new_view.token_revoked_at is None
        assert record.version == 3
        assert record.absolute_expires_at == session.absolute_expires_at
    assert is_token_valid_for_auth(
        old_view,
        now=rotate_now + timedelta(seconds=30),
        idle_seconds=3600,
    ) == (True, True)
    assert is_token_valid_for_auth(
        new_view,
        now=rotate_now + timedelta(seconds=30),
        idle_seconds=3600,
    ) == (True, False)
    assert is_token_valid_for_auth(
        old_view,
        now=grace_expires_at,
        idle_seconds=3600,
    ) == (False, False)

    rejected_token = _new_token("rejected", issued_at=rotate_now + timedelta(seconds=1))
    async with store.transaction() as ops:
        assert (
            await ops.rotate_token(
                session_id=session.id,
                old_token_hash=token.token_hash,
                new=rejected_token,
                now=rotate_now + timedelta(seconds=1),
                grace_expires_at=rotate_now + timedelta(seconds=61),
            )
            is False
        )
        assert await ops.find_token(rejected_token.token_hash) is None
        record = await ops.lock_session(session.id)
        assert record is not None
        assert record.version == 3

    second_rotate_now = rotate_now + timedelta(seconds=5)
    current_token = _new_token("current", issued_at=second_rotate_now)
    async with store.transaction() as ops:
        assert (
            await ops.rotate_token(
                session_id=session.id,
                old_token_hash=rotated_token.token_hash,
                new=current_token,
                now=second_rotate_now,
                grace_expires_at=second_rotate_now + timedelta(seconds=60),
            )
            is True
        )
        record = await ops.lock_session(session.id)
        assert record is not None
        assert record.version == 4
        assert record.absolute_expires_at == session.absolute_expires_at

    revoke_now = NOW + timedelta(seconds=100)
    async with store.transaction() as ops:
        assert (
            await ops.revoke_session(session.id, reason="logout", now=revoke_now)
            is True
        )
        assert (
            await ops.revoke_session(
                session.id,
                reason="logout",
                now=revoke_now + timedelta(seconds=1),
            )
            is False
        )
    async with store.transaction() as ops:
        record = await ops.lock_session(session.id)
        assert record is not None
        assert record.revoked_at == revoke_now
        assert record.revoked_reason == "logout"
        assert record.version == 5
        for token_hash in (
            token.token_hash,
            rotated_token.token_hash,
            current_token.token_hash,
        ):
            token_view = await ops.find_token(token_hash)
            assert token_view is not None
            assert token_view.revoked_at == revoke_now
            assert token_view.revoked_reason == "logout"
            assert token_view.token_revoked_at == revoke_now
            assert is_token_valid_for_auth(
                token_view,
                now=revoke_now + timedelta(seconds=1),
                idle_seconds=3600,
            ) == (False, False)
        assert (
            await ops.mark_verified(
                session.id,
                verified_at=revoke_now,
                now=revoke_now,
            )
            is False
        )
        assert (
            await ops.record_activity(
                session.id,
                now=revoke_now + timedelta(seconds=100),
                min_interval_seconds=0,
            )
            is False
        )
        assert (
            await ops.record_proof(
                session.id,
                now=revoke_now + timedelta(seconds=100),
                min_interval_seconds=0,
            )
            is False
        )
        assert (
            await ops.rotate_token(
                session_id=session.id,
                old_token_hash=current_token.token_hash,
                new=_new_token("late"),
                now=revoke_now + timedelta(seconds=1),
                grace_expires_at=revoke_now + timedelta(seconds=61),
            )
            is False
        )
        assert await ops.list_sessions(owner_id) == []

    dev1 = _new_session(
        owner_id,
        device_id=device_id,
        credential_id=credential_id,
        issued_at=NOW + timedelta(seconds=200),
    )
    dev1_initial = _new_token("dev1-initial")
    dev2 = _new_session(
        owner_id,
        device_id=device_id,
        credential_id=other_credential_id,
        issued_at=NOW + timedelta(seconds=201),
    )
    dev2_token = _new_token("dev2")
    keep = _new_session(
        owner_id,
        device_id=other_device_id,
        credential_id=other_credential_id,
        issued_at=NOW + timedelta(seconds=202),
    )
    keep_token = _new_token("keep")
    async with store.transaction() as ops:
        await ops.create_session(session=dev1, token=dev1_initial)
        await ops.create_session(session=dev2, token=dev2_token)
        await ops.create_session(session=keep, token=keep_token)
    dev1_rotate_now = NOW + timedelta(seconds=210)
    dev1_current = _new_token("dev1-current", issued_at=dev1_rotate_now)
    async with store.transaction() as ops:
        assert (
            await ops.rotate_token(
                session_id=dev1.id,
                old_token_hash=dev1_initial.token_hash,
                new=dev1_current,
                now=dev1_rotate_now,
                grace_expires_at=dev1_rotate_now + timedelta(seconds=60),
            )
            is True
        )
        assert (
            await ops.rotate_token(
                session_id=dev1.id,
                old_token_hash=keep_token.token_hash,
                new=_new_token("wrong-session"),
                now=dev1_rotate_now,
                grace_expires_at=dev1_rotate_now + timedelta(seconds=60),
            )
            is False
        )
    device_revoke_now = NOW + timedelta(seconds=220)
    async with store.transaction() as ops:
        revoked_ids = await ops.revoke_sessions_for_device(
            device_id,
            reason="device_lost",
            now=device_revoke_now,
        )
        assert revoked_ids == sorted([dev1.id, dev2.id])
        for token_hash in (
            dev1_initial.token_hash,
            dev1_current.token_hash,
            dev2_token.token_hash,
        ):
            token_view = await ops.find_token(token_hash)
            assert token_view is not None
            assert token_view.revoked_at == device_revoke_now
            assert token_view.token_revoked_at == device_revoke_now
        keep_view = await ops.find_token(keep_token.token_hash)
        assert keep_view is not None
        assert keep_view.revoked_at is None
        assert keep_view.token_revoked_at is None
        active = await ops.list_sessions(owner_id)
        assert [item.id for item in active] == [keep.id]
        assert not hasattr(active[0], "token_hash")

    cred1 = _new_session(
        owner_id,
        device_id=device_id,
        credential_id=credential_id,
        issued_at=NOW + timedelta(seconds=230),
    )
    cred1_initial = _new_token("cred1-initial")
    cred2 = _new_session(
        owner_id,
        device_id=other_device_id,
        credential_id=credential_id,
        issued_at=NOW + timedelta(seconds=231),
    )
    cred2_token = _new_token("cred2")
    cred_keep = _new_session(
        owner_id,
        device_id=device_id,
        credential_id=other_credential_id,
        issued_at=NOW + timedelta(seconds=232),
    )
    cred_keep_token = _new_token("cred-keep")
    async with store.transaction() as ops:
        await ops.create_session(session=cred1, token=cred1_initial)
        await ops.create_session(session=cred2, token=cred2_token)
        await ops.create_session(session=cred_keep, token=cred_keep_token)
    cred_rotate_now = NOW + timedelta(seconds=240)
    cred1_current = _new_token("cred1-current", issued_at=cred_rotate_now)
    async with store.transaction() as ops:
        assert (
            await ops.rotate_token(
                session_id=cred1.id,
                old_token_hash=cred1_initial.token_hash,
                new=cred1_current,
                now=cred_rotate_now,
                grace_expires_at=cred_rotate_now + timedelta(seconds=60),
            )
            is True
        )
    credential_revoke_now = NOW + timedelta(seconds=250)
    async with store.transaction() as ops:
        revoked_ids = await ops.revoke_sessions_for_credential(
            credential_id,
            reason="credential_revoked",
            now=credential_revoke_now,
        )
        assert revoked_ids == sorted([cred1.id, cred2.id])
        for token_hash in (
            cred1_initial.token_hash,
            cred1_current.token_hash,
            cred2_token.token_hash,
        ):
            token_view = await ops.find_token(token_hash)
            assert token_view is not None
            assert token_view.token_revoked_at == credential_revoke_now
        cred_keep_view = await ops.find_token(cred_keep_token.token_hash)
        assert cred_keep_view is not None
        assert cred_keep_view.revoked_at is None
        active = await ops.list_sessions(owner_id)
        assert [item.id for item in active] == [cred_keep.id, keep.id]

    async with store.transaction() as ops:
        assert (
            await ops.revoke_all_sessions(
                uuid4(),
                reason="unknown_owner",
                now=NOW + timedelta(seconds=260),
            )
            == []
        )
    all_revoke_now = NOW + timedelta(seconds=260)
    async with store.transaction() as ops:
        revoked_ids = await ops.revoke_all_sessions(
            owner_id,
            reason="global_revoke",
            now=all_revoke_now,
        )
        assert revoked_ids == sorted([keep.id, cred_keep.id])
        for token_hash in (keep_token.token_hash, cred_keep_token.token_hash):
            token_view = await ops.find_token(token_hash)
            assert token_view is not None
            assert token_view.revoked_at == all_revoke_now
            assert token_view.token_revoked_at == all_revoke_now
        assert await ops.list_sessions(owner_id) == []

    expired_session = _new_session(
        owner_id,
        device_id=device_id,
        credential_id=credential_id,
        issued_at=NOW - timedelta(hours=2),
        absolute_expires_at=NOW - timedelta(hours=1),
    )
    expired_token = _new_token("expired", issued_at=NOW - timedelta(hours=2))
    revoked_old = _new_session(
        owner_id,
        device_id=device_id,
        credential_id=credential_id,
        issued_at=NOW - timedelta(hours=3),
        last_activity_at=NOW,
        absolute_expires_at=NOW + timedelta(hours=1),
    )
    revoked_old_initial = _new_token("revoked-old", issued_at=NOW - timedelta(hours=3))
    revoked_recent = _new_session(
        owner_id,
        device_id=device_id,
        credential_id=credential_id,
        issued_at=NOW - timedelta(hours=3),
        last_activity_at=NOW - timedelta(minutes=30),
        absolute_expires_at=NOW + timedelta(hours=1),
    )
    revoked_recent_token = _new_token(
        "revoked-recent", issued_at=NOW - timedelta(hours=3)
    )
    idle_old = _new_session(
        owner_id,
        device_id=device_id,
        credential_id=credential_id,
        issued_at=NOW - timedelta(hours=4),
        last_activity_at=NOW - timedelta(hours=2),
        absolute_expires_at=NOW + timedelta(hours=1),
    )
    idle_old_token = _new_token("idle-old", issued_at=NOW - timedelta(hours=4))
    idle_recent = _new_session(
        owner_id,
        device_id=device_id,
        credential_id=credential_id,
        issued_at=NOW - timedelta(hours=4),
        last_activity_at=NOW - timedelta(minutes=30),
        absolute_expires_at=NOW + timedelta(hours=1),
    )
    idle_recent_token = _new_token("idle-recent", issued_at=NOW - timedelta(hours=4))
    active_session = _new_session(
        owner_id,
        device_id=device_id,
        credential_id=credential_id,
        issued_at=NOW - timedelta(hours=1),
        last_activity_at=NOW,
        absolute_expires_at=NOW + timedelta(hours=1),
    )
    active_token = _new_token("active", issued_at=NOW - timedelta(hours=1))
    retired_session = _new_session(
        owner_id,
        device_id=device_id,
        credential_id=credential_id,
        issued_at=NOW - timedelta(hours=2),
        last_activity_at=NOW,
        absolute_expires_at=NOW + timedelta(hours=1),
    )
    retired_old_token = _new_token("retired-old", issued_at=NOW - timedelta(hours=2))
    retired_current_token = _new_token(
        "retired-current", issued_at=NOW - timedelta(hours=1)
    )
    async with store.transaction() as ops:
        await ops.create_session(session=expired_session, token=expired_token)
        await ops.create_session(session=revoked_old, token=revoked_old_initial)
        await ops.create_session(session=revoked_recent, token=revoked_recent_token)
        await ops.create_session(session=idle_old, token=idle_old_token)
        await ops.create_session(session=idle_recent, token=idle_recent_token)
        await ops.create_session(session=active_session, token=active_token)
        await ops.create_session(session=retired_session, token=retired_old_token)
    revoked_old_rotate_now = NOW - timedelta(hours=2, minutes=30)
    revoked_old_current = _new_token(
        "revoked-old-current", issued_at=revoked_old_rotate_now
    )
    async with store.transaction() as ops:
        assert (
            await ops.rotate_token(
                session_id=revoked_old.id,
                old_token_hash=revoked_old_initial.token_hash,
                new=revoked_old_current,
                now=revoked_old_rotate_now,
                grace_expires_at=revoked_old_rotate_now + timedelta(minutes=10),
            )
            is True
        )
        assert (
            await ops.revoke_session(
                revoked_old.id,
                reason="old_revoke",
                now=NOW - timedelta(hours=2),
            )
            is True
        )
        assert (
            await ops.revoke_session(
                revoked_recent.id,
                reason="recent_revoke",
                now=NOW - timedelta(seconds=10),
            )
            is True
        )
        assert (
            await ops.rotate_token(
                session_id=retired_session.id,
                old_token_hash=retired_old_token.token_hash,
                new=retired_current_token,
                now=NOW - timedelta(hours=1),
                grace_expires_at=NOW - timedelta(minutes=30),
            )
            is True
        )
        assert (
            await ops.rotate_token(
                session_id=expired_session.id,
                old_token_hash=expired_token.token_hash,
                new=_new_token("expired-new"),
                now=NOW,
                grace_expires_at=NOW + timedelta(seconds=60),
            )
            is False
        )
        assert (
            await ops.mark_verified(
                expired_session.id,
                verified_at=NOW,
                now=NOW,
            )
            is False
        )

    if backend.engine is not None:
        async with backend.engine.begin() as connection:
            await connection.execute(
                auth_revocation.insert().values(
                    entity_type="auth_session",
                    entity_id=revoked_old.id,
                    revoked_at=NOW,
                    reason="synthetic",
                    actor="owner",
                    trace_id=uuid4(),
                )
            )
            await connection.execute(
                auth_audit.insert().values(
                    event="synthetic.prune",
                    outcome="ok",
                    trace_id=uuid4(),
                    occurred_at=NOW,
                    actor_id=owner_id,
                    session_id=revoked_old.id,
                    status_code=200,
                )
            )

    async with store.transaction() as ops:
        pruned = await ops.prune_expired_sessions(
            now=NOW,
            idle_cutoff=NOW - timedelta(hours=1),
            retention_grace_seconds=60,
        )
    assert pruned == 3
    async with store.transaction() as ops:
        for deleted_session, deleted_token in (
            (expired_session, expired_token),
            (revoked_old, revoked_old_initial),
            (revoked_old, revoked_old_current),
            (idle_old, idle_old_token),
        ):
            assert await ops.find_token(deleted_token.token_hash) is None
            assert await ops.lock_session(deleted_session.id) is None
        assert await ops.find_token(retired_old_token.token_hash) is None
        kept_current = await ops.find_token(retired_current_token.token_hash)
        assert kept_current is not None
        assert await ops.lock_session(retired_session.id) is not None
        recent_view = await ops.find_token(revoked_recent_token.token_hash)
        assert recent_view is not None
        assert recent_view.revoked_at == NOW - timedelta(seconds=10)
        assert await ops.find_token(idle_recent_token.token_hash) is not None
        assert await ops.find_token(active_token.token_hash) is not None
        active = await ops.list_sessions(owner_id)
        assert {item.id for item in active} == {
            idle_recent.id,
            active_session.id,
            retired_session.id,
        }
    if backend.engine is not None:
        async with backend.engine.connect() as connection:
            revocations = (
                (await connection.execute(select(auth_revocation.c.id))).scalars().all()
            )
            audits = (
                await connection.execute(
                    select(auth_audit.c.id).where(auth_audit.c.event != "auth.migrated")
                )
            ).scalars().all()
        assert len(revocations) == 1
        assert len(audits) == 1


def _token_view(**overrides: Any) -> TokenSessionView:
    base = TokenSessionView(
        token_id=uuid4(),
        session_id=uuid4(),
        csrf_hash="csrf",
        token_issued_at=NOW,
        retired_at=None,
        grace_expires_at=None,
        token_revoked_at=None,
        owner_id=uuid4(),
        device_id=uuid4(),
        initial_credential_id=uuid4(),
        auth_method="passkey",
        binding_level=1,
        issued_at=NOW,
        last_activity_at=NOW,
        last_proof_at=None,
        last_verified_at=None,
        absolute_expires_at=NOW + timedelta(hours=1),
        revoked_at=None,
        revoked_reason=None,
        recovery=False,
        version=1,
    )
    return replace(base, **overrides)


def test_token_validity_boundaries() -> None:
    assert is_token_valid_for_auth(
        _token_view(), now=NOW + timedelta(seconds=10), idle_seconds=60
    ) == (True, False)
    assert is_token_valid_for_auth(
        _token_view(revoked_at=NOW), now=NOW, idle_seconds=60
    ) == (False, False)
    assert is_token_valid_for_auth(
        _token_view(token_revoked_at=NOW), now=NOW, idle_seconds=60
    ) == (False, False)
    assert is_token_valid_for_auth(
        _token_view(absolute_expires_at=NOW + timedelta(seconds=10)),
        now=NOW + timedelta(seconds=10),
        idle_seconds=60,
    ) == (False, False)
    assert is_token_valid_for_auth(
        _token_view(last_activity_at=NOW),
        now=NOW + timedelta(seconds=60),
        idle_seconds=60,
    ) == (False, False)
    assert is_token_valid_for_auth(
        _token_view(
            retired_at=NOW,
            grace_expires_at=NOW + timedelta(seconds=60),
        ),
        now=NOW + timedelta(seconds=30),
        idle_seconds=60,
    ) == (True, True)
    assert is_token_valid_for_auth(
        _token_view(
            retired_at=NOW,
            grace_expires_at=NOW + timedelta(seconds=60),
        ),
        now=NOW + timedelta(seconds=60),
        idle_seconds=60,
    ) == (False, False)
    assert is_token_valid_for_auth(
        _token_view(retired_at=NOW, grace_expires_at=None),
        now=NOW,
        idle_seconds=60,
    ) == (False, False)


def test_memory_store_rolls_back_on_exception_and_is_fail_closed() -> None:
    asyncio.run(_memory_rollback())


async def _memory_rollback() -> None:
    store = MemorySessionTokenStore()
    owner_id = uuid4()
    device_id = uuid4()
    session = _new_session(owner_id, device_id=device_id)
    token = _new_token("rollback")
    with pytest.raises(RuntimeError):
        async with store.transaction() as ops:
            await ops.create_session(session=session, token=token)
            raise RuntimeError("abort")
    async with store.transaction() as ops:
        assert await ops.find_token(token.token_hash) is None
        assert await ops.lock_session(session.id) is None
        assert await ops.list_sessions(owner_id) == []
    store.available = False
    with pytest.raises(AuthUnavailable):
        async with store.transaction() as ops:
            await ops.list_sessions(owner_id)


def test_postgres_concurrent_rotate_only_one_succeeds(postgres_dsn: str) -> None:
    asyncio.run(_concurrent_rotate(postgres_dsn))


async def _concurrent_rotate(dsn: str) -> None:
    async with _open_backend("postgres", dsn, pool_size=8) as backend:
        store = backend.store
        session = _new_session(
            backend.owner_id,
            device_id=backend.device_id,
            credential_id=backend.credential_id,
        )
        initial = _new_token("initial")
        async with store.transaction() as ops:
            await ops.create_session(session=session, token=initial)
        rotate_now = NOW + timedelta(seconds=10)
        grace_expires_at = rotate_now + timedelta(seconds=60)
        candidates = [
            _new_token(f"candidate-{index}", issued_at=rotate_now) for index in range(4)
        ]

        async def attempt(candidate: NewSessionToken) -> bool:
            async with store.transaction() as ops:
                return await ops.rotate_token(
                    session_id=session.id,
                    old_token_hash=initial.token_hash,
                    new=candidate,
                    now=rotate_now,
                    grace_expires_at=grace_expires_at,
                )

        results = await asyncio.gather(
            *(attempt(candidate) for candidate in candidates)
        )
        assert results.count(True) == 1
        assert results.count(False) == len(candidates) - 1

        async with store.transaction() as ops:
            old_view = await ops.find_token(initial.token_hash)
            assert old_view is not None
            assert old_view.retired_at == rotate_now
            assert old_view.grace_expires_at == grace_expires_at
            assert old_view.version == 2
            present: list[TokenSessionView] = []
            for candidate in candidates:
                view = await ops.find_token(candidate.token_hash)
                if view is not None:
                    present.append(view)
            assert len(present) == 1
            assert present[0].retired_at is None
            assert present[0].grace_expires_at is None
            assert present[0].version == 2
            record: SessionRecord | None = await ops.lock_session(session.id)
            assert record is not None
            assert record.version == 2


def test_postgres_concurrent_rotate_and_revoke_keeps_revocation(
    postgres_dsn: str,
) -> None:
    asyncio.run(_concurrent_rotate_revoke(postgres_dsn))


async def _concurrent_rotate_revoke(dsn: str) -> None:
    async with _open_backend("postgres", dsn, pool_size=8) as backend:
        store = backend.store

        async def rotate(
            *,
            session_id: UUID,
            old_token_hash: str,
            new: NewSessionToken,
            now: datetime,
            grace_expires_at: datetime,
        ) -> bool:
            async with store.transaction() as ops:
                return await ops.rotate_token(
                    session_id=session_id,
                    old_token_hash=old_token_hash,
                    new=new,
                    now=now,
                    grace_expires_at=grace_expires_at,
                )

        async def revoke(*, session_id: UUID, reason: str, now: datetime) -> bool:
            async with store.transaction() as ops:
                return await ops.revoke_session(
                    session_id,
                    reason=reason,
                    now=now,
                )

        for index in range(3):
            session = _new_session(
                backend.owner_id,
                device_id=backend.device_id,
                credential_id=backend.credential_id,
                issued_at=NOW + timedelta(seconds=index * 10),
                absolute_expires_at=NOW + timedelta(hours=1),
            )
            initial = _new_token(f"initial-{index}")
            async with store.transaction() as ops:
                await ops.create_session(session=session, token=initial)
            rotate_now = NOW + timedelta(seconds=5 + index * 10)
            grace_expires_at = rotate_now + timedelta(seconds=60)
            candidate = _new_token(f"candidate-{index}", issued_at=rotate_now)
            revoke_now = rotate_now

            rotate_result, revoke_result = await asyncio.gather(
                rotate(
                    session_id=session.id,
                    old_token_hash=initial.token_hash,
                    new=candidate,
                    now=rotate_now,
                    grace_expires_at=grace_expires_at,
                ),
                revoke(
                    session_id=session.id,
                    reason="concurrent_revoke",
                    now=revoke_now,
                ),
            )
            assert revoke_result is True
            async with store.transaction() as ops:
                record = await ops.lock_session(session.id)
                assert record is not None
                assert record.revoked_at == revoke_now
                assert record.revoked_reason == "concurrent_revoke"
                assert record.version == (3 if rotate_result else 2)
                old_view = await ops.find_token(initial.token_hash)
                assert old_view is not None
                assert old_view.revoked_at == revoke_now
                assert old_view.token_revoked_at == revoke_now
                candidate_view = await ops.find_token(candidate.token_hash)
                if rotate_result:
                    assert candidate_view is not None
                    assert candidate_view.revoked_at == revoke_now
                    assert candidate_view.token_revoked_at == revoke_now
                else:
                    assert candidate_view is None
                assert (
                    await ops.rotate_token(
                        session_id=session.id,
                        old_token_hash=initial.token_hash,
                        new=_new_token(f"late-{index}"),
                        now=revoke_now + timedelta(seconds=1),
                        grace_expires_at=revoke_now + timedelta(seconds=61),
                    )
                    is False
                )
                record_after = await ops.lock_session(session.id)
                assert record_after is not None
                assert record_after.revoked_at == revoke_now


def test_postgres_distinct_sessions_do_not_share_global_lock(
    postgres_dsn: str,
) -> None:
    asyncio.run(_distinct_sessions(postgres_dsn))


async def _distinct_sessions(dsn: str) -> None:
    async with _open_backend("postgres", dsn, pool_size=4) as backend:
        store = backend.store
        first = _new_session(
            backend.owner_id,
            device_id=backend.device_id,
            credential_id=backend.credential_id,
            issued_at=NOW,
        )
        second = _new_session(
            backend.owner_id,
            device_id=backend.other_device_id,
            credential_id=backend.other_credential_id,
            issued_at=NOW + timedelta(seconds=1),
        )
        first_token = _new_token("first")
        second_token = _new_token("second")
        async with store.transaction() as ops:
            await ops.create_session(session=first, token=first_token)
            await ops.create_session(session=second, token=second_token)

        assert backend.engine is not None
        async with backend.engine.connect() as connection:
            version = str(await connection.scalar(text("SELECT version()")))
        if "pglite" in version.lower():
            # PGlite's socket server serializes transactions globally, so two
            # transactions cannot overlap. Still exercise concurrent requests
            # on distinct sessions and verify they do not interfere.
            first_new = _new_token("first-new", issued_at=NOW + timedelta(seconds=10))
            second_new = _new_token("second-new", issued_at=NOW + timedelta(seconds=11))

            async def rotate_first() -> bool:
                async with store.transaction() as ops:
                    return await ops.rotate_token(
                        session_id=first.id,
                        old_token_hash=first_token.token_hash,
                        new=first_new,
                        now=NOW + timedelta(seconds=10),
                        grace_expires_at=NOW + timedelta(seconds=70),
                    )

            async def rotate_second() -> bool:
                async with store.transaction() as ops:
                    return await ops.rotate_token(
                        session_id=second.id,
                        old_token_hash=second_token.token_hash,
                        new=second_new,
                        now=NOW + timedelta(seconds=11),
                        grace_expires_at=NOW + timedelta(seconds=71),
                    )

            results = await asyncio.gather(rotate_first(), rotate_second())
            assert results == [True, True]
            async with store.transaction() as ops:
                first_record = await ops.lock_session(first.id)
                second_record = await ops.lock_session(second.id)
                assert first_record is not None
                assert first_record.version == 2
                assert second_record is not None
                assert second_record.version == 2
            return

        locked = asyncio.Event()
        release = asyncio.Event()

        async def hold_first() -> None:
            async with store.transaction() as ops:
                record = await ops.lock_session(first.id)
                assert record is not None
                locked.set()
                await release.wait()

        holder = asyncio.create_task(hold_first())
        try:
            await asyncio.wait_for(locked.wait(), timeout=5)
            async with store.transaction() as ops:
                record = await asyncio.wait_for(
                    ops.lock_session(second.id),
                    timeout=5,
                )
                assert record is not None
                assert record.id == second.id
        finally:
            release.set()
            await holder
