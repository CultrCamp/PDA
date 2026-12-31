"""Backup restore ledger verification and restore guard tests (#485 / V22)."""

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
    RevocationRecord,
)
from pda_persistence.auth_restore import (
    AuthBackupManifest,
    capture_auth_backup_manifest,
    clear_restore_guard_after_uv,
    is_restore_guard_active,
    verify_and_apply_auth_restore,
)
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


@dataclass(frozen=True)
class Seeded:
    owner_id: UUID
    device1: UUID
    device2: UUID
    key1: UUID
    key2: UUID
    key_extra: UUID
    credential1: UUID
    credential2: UUID
    session1: UUID
    session2: UUID
    token1_hash: str
    token2_hash: str
    challenge1_hash: str
    challenge2_hash: str
    challenge2_id: UUID
    recovery_code_id: UUID
    setup_token_hash: str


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


def _device(owner_id: UUID, device_id: UUID, *, name: str) -> NewDevice:
    return NewDevice(
        id=device_id,
        owner_id=owner_id,
        name=name,
        client_type="browser",
        created_at=NOW,
        assurance_level=1,
        trust_state="trusted",
        trust_established_at=NOW,
        trust_expires_at=NOW + timedelta(days=30),
        capabilities={"pwa": True},
    )


def _device_key(device_id: UUID, key_pk: UUID, key_id: str) -> NewDeviceKey:
    return NewDeviceKey(
        id=key_pk,
        device_id=device_id,
        key_id=key_id,
        public_key_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y"},
        created_at=NOW,
    )


def _credential(
    owner_id: UUID, credential_pk: UUID, credential_id: str
) -> NewPasskeyCredential:
    return NewPasskeyCredential(
        id=credential_pk,
        owner_id=owner_id,
        credential_id=credential_id,
        public_key=b"pk",
        created_at=NOW,
    )


def _session(
    owner_id: UUID,
    *,
    session_id: UUID,
    device_id: UUID,
    credential_id: UUID,
    last_verified_at: datetime | None = None,
    recovery: bool = False,
) -> NewSession:
    return NewSession(
        id=session_id,
        owner_id=owner_id,
        auth_method="recovery" if recovery else "passkey",
        issued_at=NOW,
        last_activity_at=NOW,
        absolute_expires_at=NOW + timedelta(hours=1),
        device_id=device_id,
        initial_credential_id=credential_id,
        last_verified_at=last_verified_at,
        recovery=recovery,
        binding_level=0 if recovery else 1,
    )


def _token(label: str) -> NewSessionToken:
    return NewSessionToken(
        id=uuid4(),
        token_hash=f"{label}-{uuid4()}",
        csrf_hash=f"csrf-{uuid4()}",
        issued_at=NOW,
    )


def _challenge(
    *,
    challenge_id: UUID,
    challenge_hash: str,
    session_id: UUID,
    device_id: UUID,
) -> NewChallenge:
    return NewChallenge(
        id=challenge_id,
        purpose="login",
        challenge_hash=challenge_hash,
        binding_type="origin",
        binding_id=ORIGIN,
        created_at=NOW,
        expires_at=NOW + timedelta(seconds=120),
        session_id=session_id,
        device_id=device_id,
        action_hash="action-hash",
        state={"ceremony": "login"},
    )


async def _seed_baseline(store: NormalizedAuthStoreProtocol) -> Seeded:
    owner_id = uuid4()
    device1 = uuid4()
    device2 = uuid4()
    key1 = uuid4()
    key2 = uuid4()
    key_extra = uuid4()
    credential1 = uuid4()
    credential2 = uuid4()
    session1 = uuid4()
    session2 = uuid4()
    token1 = _token("token1")
    token2 = _token("token2")
    challenge1_hash = f"challenge1-{uuid4()}"
    challenge2_hash = f"challenge2-{uuid4()}"
    challenge2_id = uuid4()
    recovery_code_id = uuid4()
    setup_token_hash = f"setup-{uuid4()}"

    async with store.transaction() as tx:
        assert await tx.credentials.replace_setup_token(
            token_hash=setup_token_hash,
            expires_at=NOW + timedelta(hours=1),
            now=NOW,
        )
        assert await tx.devices.create_owner(
            owner_id, now=NOW, display_name="Synthetic Owner"
        )
        await tx.devices.insert_device(_device(owner_id, device1, name="Phone"))
        await tx.devices.insert_device(_device(owner_id, device2, name="Tablet"))
        assert await tx.devices.insert_device_key(
            _device_key(device1, key1, f"key1-{uuid4()}")
        )
        assert await tx.devices.insert_device_key(
            _device_key(device2, key2, f"key2-{uuid4()}")
        )
        assert await tx.devices.insert_device_key(
            _device_key(device2, key_extra, f"key-extra-{uuid4()}")
        )
        assert await tx.credentials.insert_credential(
            _credential(owner_id, credential1, f"cred1-{uuid4()}")
        )
        assert await tx.credentials.insert_credential(
            _credential(owner_id, credential2, f"cred2-{uuid4()}")
        )
        await tx.sessions.create_session(
            session=_session(
                owner_id,
                session_id=session1,
                device_id=device1,
                credential_id=credential1,
            ),
            token=token1,
        )
        await tx.sessions.create_session(
            session=_session(
                owner_id,
                session_id=session2,
                device_id=device2,
                credential_id=credential1,
            ),
            token=token2,
        )
        assert await tx.credentials.insert_challenge(
            _challenge(
                challenge_id=uuid4(),
                challenge_hash=challenge1_hash,
                session_id=session1,
                device_id=device1,
            )
        )
        assert await tx.credentials.insert_challenge(
            _challenge(
                challenge_id=challenge2_id,
                challenge_hash=challenge2_hash,
                session_id=session2,
                device_id=device2,
            )
        )
        await tx.credentials.replace_recovery_codes(
            owner_id,
            records=[
                NewRecoveryCode(
                    id=recovery_code_id,
                    salt="synthetic-salt",
                    digest="synthetic-digest",
                    expires_at=NOW + timedelta(days=1),
                )
            ],
            now=NOW,
        )
        await tx.append_audit(
            AuthAuditRecord(
                event="auth.seed",
                outcome="ok",
                trace_id=uuid4(),
                occurred_at=NOW,
                actor_id=owner_id,
                status_code=200,
            )
        )
    return Seeded(
        owner_id=owner_id,
        device1=device1,
        device2=device2,
        key1=key1,
        key2=key2,
        key_extra=key_extra,
        credential1=credential1,
        credential2=credential2,
        session1=session1,
        session2=session2,
        token1_hash=token1.token_hash,
        token2_hash=token2.token_hash,
        challenge1_hash=challenge1_hash,
        challenge2_hash=challenge2_hash,
        challenge2_id=challenge2_id,
        recovery_code_id=recovery_code_id,
        setup_token_hash=setup_token_hash,
    )


async def _audit_events(backend: Backend) -> list[str]:
    if backend.memory is not None:
        return [record.event for record in backend.memory.audit_records]
    assert backend.sessions is not None
    async with backend.sessions() as session:
        rows = (
            (
                await session.execute(
                    select(auth_audit.c.event).order_by(auth_audit.c.id)
                )
            )
            .scalars()
            .all()
        )
    return list(rows)


def _external_ledger(seeded: Seeded, *, now: datetime) -> list[RevocationRecord]:
    return [
        RevocationRecord(
            id=1,
            entity_type="auth_session",
            entity_id=seeded.session1,
            revoked_at=now,
            reason="owner_revoked",
            actor="owner",
            trace_id=uuid4(),
        ),
        RevocationRecord(
            id=2,
            entity_type="device",
            entity_id=seeded.device1,
            revoked_at=now + timedelta(seconds=1),
            reason="device_lost",
            actor="owner",
            trace_id=uuid4(),
        ),
        RevocationRecord(
            id=3,
            entity_type="passkey_credential",
            entity_id=seeded.credential2,
            revoked_at=now + timedelta(seconds=2),
            reason="owner_revoked",
            actor="owner",
            trace_id=uuid4(),
        ),
        RevocationRecord(
            id=4,
            entity_type="device_key",
            entity_id=seeded.key_extra,
            revoked_at=now + timedelta(seconds=3),
            reason="key_lost",
            actor="owner",
            trace_id=uuid4(),
        ),
        RevocationRecord(
            id=5,
            entity_type="auth_challenge",
            entity_id=seeded.challenge2_id,
            revoked_at=now + timedelta(seconds=4),
            reason="owner_revoked",
            actor="owner",
            trace_id=uuid4(),
        ),
        RevocationRecord(
            id=6,
            entity_type="recovery_code",
            entity_id=seeded.recovery_code_id,
            revoked_at=now + timedelta(seconds=5),
            reason="owner_revoked",
            actor="owner",
            trace_id=uuid4(),
        ),
    ]


def test_capture_auth_backup_manifest(backend_kind: tuple[str, str | None]) -> None:
    asyncio.run(_capture_manifest(backend_kind))


async def _capture_manifest(backend_kind: tuple[str, str | None]) -> None:
    kind, dsn = backend_kind
    async with _open_backend(kind, dsn) as backend:
        seeded = await _seed_baseline(backend.store)
        captured_at = NOW + timedelta(seconds=2)
        async with backend.store.transaction() as tx:
            assert not await is_restore_guard_active(tx)
            await tx.devices.append_revocation(
                entity_type="auth_session",
                entity_id=seeded.session1,
                reason="owner_revoked",
                actor="owner",
                trace_id=uuid4(),
                now=NOW + timedelta(seconds=1),
            )
            manifest = await capture_auth_backup_manifest(tx, now=captured_at)
            expected_high_water = await tx.devices.get_revocation_high_water()
        assert isinstance(manifest, AuthBackupManifest)
        assert manifest.revocation_high_water == expected_high_water == 1
        assert manifest.schema_version == 1
        assert manifest.captured_at == captured_at.astimezone(UTC)
        assert len(manifest.revocations) == 1
        assert manifest.revocation_count == 1
        assert manifest.revocations[0].entity_id == seeded.session1
        assert manifest.audit_row_count == len(await _audit_events(backend))


def test_normal_restore_replays_revocations_without_resurrection(
    backend_kind: tuple[str, str | None],
) -> None:
    asyncio.run(_normal_restore(backend_kind))


async def _normal_restore(backend_kind: tuple[str, str | None]) -> None:
    kind, dsn = backend_kind
    async with _open_backend(kind, dsn) as backend:
        seeded = await _seed_baseline(backend.store)
        async with backend.store.transaction() as tx:
            manifest = await capture_auth_backup_manifest(tx, now=NOW)

        external = _external_ledger(seeded, now=NOW + timedelta(minutes=1))
        restore_now = NOW + timedelta(minutes=2)
        trace_id = uuid4()
        async with backend.store.transaction() as tx:
            result = await verify_and_apply_auth_restore(
                tx,
                known_high_water=len(external),
                external_revocations=external,
                expected_audit_count=manifest.audit_row_count,
                now=restore_now,
                trace_id=trace_id,
                actor="operator",
            )
        assert result.restore_guard_active is False
        assert result.reason is None
        assert result.high_water == len(external) == 6
        assert result.appended_revocations == 6
        assert result.revoked_credentials == 1
        assert result.revoked_devices == 1
        assert result.revoked_device_keys == 2

        async with backend.store.transaction() as tx:
            meta = await tx.devices.get_auth_meta()
            assert meta.revocation_high_water == 6
            assert meta.restore_guard_at is None
            assert not await is_restore_guard_active(tx)

            owner = await tx.devices.get_owner()
            assert owner is not None and owner.id == seeded.owner_id

            session1 = await tx.sessions.lock_session(seeded.session1)
            assert session1 is not None and session1.revoked_at is not None
            token1 = await tx.sessions.find_token(seeded.token1_hash)
            assert token1 is not None
            assert token1.revoked_at is not None or token1.token_revoked_at is not None

            session2 = await tx.sessions.lock_session(seeded.session2)
            assert session2 is not None and session2.revoked_at is None
            token2 = await tx.sessions.find_token(seeded.token2_hash)
            assert token2 is not None
            assert token2.revoked_at is None and token2.token_revoked_at is None

            device1 = await tx.devices.get_device(seeded.device1)
            assert device1 is not None
            assert device1.trust_state == "revoked"
            assert device1.revoked_at is not None
            device2 = await tx.devices.get_device(seeded.device2)
            assert device2 is not None
            assert device2.trust_state == "trusted"
            assert device2.revoked_at is None

            assert (
                await tx.devices.list_device_keys(seeded.device1, active_only=True)
                == []
            )
            keys1 = await tx.devices.list_device_keys(seeded.device1)
            assert keys1 and all(key.revoked_at is not None for key in keys1)
            keys2 = {
                key.id: key for key in await tx.devices.list_device_keys(seeded.device2)
            }
            assert keys2[seeded.key2].revoked_at is None
            assert keys2[seeded.key_extra].revoked_at is not None

            credential1 = await tx.credentials.get_credential(seeded.credential1)
            credential2 = await tx.credentials.get_credential(seeded.credential2)
            assert credential1 is not None and credential1.revoked_at is None
            assert credential2 is not None and credential2.revoked_at is not None

            assert await tx.credentials.count_active_challenges(now=restore_now) == 0
            active_codes = await tx.credentials.list_active_recovery_codes(
                seeded.owner_id, now=restore_now
            )
            assert all(code.id != seeded.recovery_code_id for code in active_codes)

            ledger = await tx.devices.list_revocations(after_id=0, limit=100)
            assert len(ledger) == 6
            assert {record.entity_type for record in ledger} == {
                "auth_session",
                "device",
                "passkey_credential",
                "device_key",
                "auth_challenge",
                "recovery_code",
            }

        events = await _audit_events(backend)
        assert "auth.restore_verified" in events
        assert "auth.restore_guard_activated" not in events

        async with backend.store.transaction() as tx:
            replay = await verify_and_apply_auth_restore(
                tx,
                known_high_water=6,
                external_revocations=external,
                expected_audit_count=manifest.audit_row_count,
                now=restore_now + timedelta(seconds=1),
                trace_id=uuid4(),
                actor="operator",
            )
        assert replay.restore_guard_active is False
        assert replay.appended_revocations == 0
        assert replay.high_water == 6
        async with backend.store.transaction() as tx:
            assert len(await tx.devices.list_revocations(after_id=0, limit=100)) == 6
        events = await _audit_events(backend)
        assert events.count("auth.restore_verified") == 2


@pytest.mark.parametrize(
    "scenario",
    [
        "incomplete_ledger",
        "unproven_high_water",
        "audit_regressed",
        "ledger_count_gap",
    ],
)
def test_restore_guard_invalidates_state_and_preserves_owner_credentials(
    backend_kind: tuple[str, str | None], scenario: str
) -> None:
    asyncio.run(_restore_guard(backend_kind, scenario))


async def _restore_guard(backend_kind: tuple[str, str | None], scenario: str) -> None:
    kind, dsn = backend_kind
    async with _open_backend(kind, dsn) as backend:
        seeded = await _seed_baseline(backend.store)
        async with backend.store.transaction() as tx:
            manifest = await capture_auth_backup_manifest(tx, now=NOW)

        restore_now = NOW + timedelta(minutes=10)
        expected_revocation_count: int | None = None
        if scenario == "incomplete_ledger":
            known_high_water: int | None = 2
            external = [
                RevocationRecord(
                    id=2,
                    entity_type="device",
                    entity_id=seeded.device1,
                    revoked_at=NOW + timedelta(minutes=5),
                    reason="device_lost",
                    actor="owner",
                    trace_id=uuid4(),
                )
            ]
            expected_audit_count: int | None = manifest.audit_row_count
            expected_reason = "revocation_ledger_incomplete"
        elif scenario == "unproven_high_water":
            known_high_water = None
            external = []
            expected_audit_count = manifest.audit_row_count
            expected_reason = "high_water_unproven"
        elif scenario == "ledger_count_gap":
            known_high_water = 0
            external = []
            expected_audit_count = manifest.audit_row_count
            expected_revocation_count = 1
            expected_reason = "restored_ledger_incomplete"
        else:
            known_high_water = 0
            external = []
            expected_audit_count = manifest.audit_row_count + 1
            expected_reason = "audit_count_regressed"

        async with backend.store.transaction() as tx:
            result = await verify_and_apply_auth_restore(
                tx,
                known_high_water=known_high_water,
                external_revocations=external,
                expected_audit_count=expected_audit_count,
                expected_revocation_count=expected_revocation_count,
                now=restore_now,
                trace_id=uuid4(),
                actor="operator",
            )
        assert result.restore_guard_active is True
        assert result.reason == expected_reason

        async with backend.store.transaction() as tx:
            assert await is_restore_guard_active(tx)
            meta = await tx.devices.get_auth_meta()
            assert meta.restore_guard_at == restore_now

            owner = await tx.devices.get_owner()
            assert owner is not None and owner.id == seeded.owner_id
            assert await tx.sessions.list_sessions(seeded.owner_id) == []
            for session_id in (seeded.session1, seeded.session2):
                session = await tx.sessions.lock_session(session_id)
                assert session is not None and session.revoked_at is not None
            for token_hash in (seeded.token1_hash, seeded.token2_hash):
                token = await tx.sessions.find_token(token_hash)
                assert token is not None
                assert (
                    token.revoked_at is not None or token.token_revoked_at is not None
                )

            for device_id in (seeded.device1, seeded.device2):
                device = await tx.devices.get_device(device_id)
                assert device is not None
                assert device.trust_state == "revoked"
                assert device.revoked_at is not None
                keys = await tx.devices.list_device_keys(device_id)
                assert keys and all(key.revoked_at is not None for key in keys)
                assert (
                    await tx.devices.list_device_keys(device_id, active_only=True) == []
                )

            assert await tx.credentials.count_active_challenges(now=restore_now) == 0
            setup = await tx.credentials.get_setup_token(seeded.setup_token_hash)
            assert setup is not None and setup.consumed_at is not None
            assert not await tx.credentials.has_active_setup_token(now=restore_now)

            active_credentials = await tx.credentials.list_credentials(
                seeded.owner_id, active_only=True
            )
            assert {credential.id for credential in active_credentials} == {
                seeded.credential1,
                seeded.credential2,
            }
            all_credentials = await tx.credentials.list_credentials(seeded.owner_id)
            assert {credential.id for credential in all_credentials} == {
                seeded.credential1,
                seeded.credential2,
            }

            assert (
                await tx.credentials.replace_setup_token(
                    token_hash=f"new-setup-{uuid4()}",
                    expires_at=restore_now + timedelta(hours=1),
                    now=restore_now,
                )
                is False
            )
            assert await tx.devices.create_owner(uuid4(), now=restore_now) is False

        events = await _audit_events(backend)
        assert "auth.restore_guard_activated" in events
        assert "auth.restore_verified" not in events


def test_clear_restore_guard_after_uv(backend_kind: tuple[str, str | None]) -> None:
    asyncio.run(_clear_guard(backend_kind))


async def _clear_guard(backend_kind: tuple[str, str | None]) -> None:
    kind, dsn = backend_kind
    async with _open_backend(kind, dsn) as backend:
        seeded = await _seed_baseline(backend.store)
        async with backend.store.transaction() as tx:
            manifest = await capture_auth_backup_manifest(tx, now=NOW)
        async with backend.store.transaction() as tx:
            result = await verify_and_apply_auth_restore(
                tx,
                known_high_water=None,
                external_revocations=[],
                expected_audit_count=manifest.audit_row_count,
                now=NOW + timedelta(minutes=1),
                trace_id=uuid4(),
                actor="operator",
            )
        assert result.restore_guard_active is True

        clear_now = NOW + timedelta(minutes=5)
        fresh_verified_at = clear_now - timedelta(seconds=30)
        stale_verified_at = clear_now - timedelta(seconds=301)
        missing_uv_session = uuid4()
        stale_uv_session = uuid4()
        recovery_session = uuid4()
        revoked_session = uuid4()
        fresh_session = uuid4()
        async with backend.store.transaction() as tx:
            for session_id, last_verified_at, recovery in (
                (missing_uv_session, None, False),
                (stale_uv_session, stale_verified_at, False),
                (recovery_session, fresh_verified_at, True),
                (revoked_session, fresh_verified_at, False),
                (fresh_session, fresh_verified_at, False),
            ):
                await tx.sessions.create_session(
                    session=_session(
                        seeded.owner_id,
                        session_id=session_id,
                        device_id=seeded.device1,
                        credential_id=seeded.credential1,
                        last_verified_at=last_verified_at,
                        recovery=recovery,
                    ),
                    token=_token(f"uv-{session_id}"),
                )
            assert await tx.sessions.revoke_session(
                revoked_session,
                reason="owner_revoked",
                now=clear_now - timedelta(seconds=5),
            )

        async with backend.store.transaction() as tx:
            with pytest.raises(AuthUnavailable):
                await clear_restore_guard_after_uv(
                    tx,
                    owner_id=uuid4(),
                    session_id=fresh_session,
                    now=clear_now,
                    trace_id=uuid4(),
                )
        async with backend.store.transaction() as tx:
            assert await is_restore_guard_active(tx)

        for session_id in (
            missing_uv_session,
            stale_uv_session,
            recovery_session,
            revoked_session,
        ):
            async with backend.store.transaction() as tx:
                with pytest.raises(ValueError, match="uv_reauth_required"):
                    await clear_restore_guard_after_uv(
                        tx,
                        owner_id=seeded.owner_id,
                        session_id=session_id,
                        now=clear_now,
                        trace_id=uuid4(),
                    )
        async with backend.store.transaction() as tx:
            assert await is_restore_guard_active(tx)
        events = await _audit_events(backend)
        assert events.count("auth.restore_guard_clear_denied") == 4

        async with backend.store.transaction() as tx:
            revoked = await tx.credentials.revoke_all_credentials(
                seeded.owner_id,
                reason="test",
                now=clear_now,
            )
            assert len(revoked) == 2
        async with backend.store.transaction() as tx:
            with pytest.raises(AuthUnavailable):
                await clear_restore_guard_after_uv(
                    tx,
                    owner_id=seeded.owner_id,
                    session_id=fresh_session,
                    now=clear_now,
                    trace_id=uuid4(),
                )
        async with backend.store.transaction() as tx:
            assert await tx.credentials.insert_credential(
                _credential(seeded.owner_id, uuid4(), f"cred-new-{uuid4()}")
            )
        async with backend.store.transaction() as tx:
            assert await is_restore_guard_active(tx)

        clear_trace_id = uuid4()
        async with backend.store.transaction() as tx:
            await clear_restore_guard_after_uv(
                tx,
                owner_id=seeded.owner_id,
                session_id=fresh_session,
                now=clear_now,
                trace_id=clear_trace_id,
            )
        async with backend.store.transaction() as tx:
            assert not await is_restore_guard_active(tx)
            meta = await tx.devices.get_auth_meta()
            assert meta.restore_guard_at is None
        events = await _audit_events(backend)
        assert "auth.restore_guard_cleared" in events

        async with backend.store.transaction() as tx:
            with pytest.raises(ValueError, match="restore_guard_not_active"):
                await clear_restore_guard_after_uv(
                    tx,
                    owner_id=seeded.owner_id,
                    session_id=fresh_session,
                    now=clear_now + timedelta(seconds=1),
                    trace_id=uuid4(),
                )
        events = await _audit_events(backend)
        assert events.count("auth.restore_guard_clear_denied") == 5


def test_restore_replays_revocation_already_in_restored_db(
    backend_kind: tuple[str, str | None],
) -> None:
    asyncio.run(_replay_existing_revocation(backend_kind))


async def _replay_existing_revocation(
    backend_kind: tuple[str, str | None],
) -> None:
    kind, dsn = backend_kind
    async with _open_backend(kind, dsn) as backend:
        seeded = await _seed_baseline(backend.store)
        async with backend.store.transaction() as tx:
            manifest = await capture_auth_backup_manifest(tx, now=NOW)
            session_revocation_id = await tx.devices.append_revocation(
                entity_type="auth_session",
                entity_id=seeded.session1,
                reason="owner_revoked",
                actor="owner",
                trace_id=uuid4(),
                now=NOW + timedelta(seconds=1),
            )
            device_revocation_id = await tx.devices.append_revocation(
                entity_type="device",
                entity_id=seeded.device1,
                reason="device_lost",
                actor="owner",
                trace_id=uuid4(),
                now=NOW + timedelta(seconds=2),
            )
            restored_ledger = await tx.devices.list_revocations(after_id=0, limit=100)
            resurrected_session = await tx.sessions.lock_session(seeded.session1)
            resurrected_device = await tx.devices.get_device(seeded.device1)
            assert resurrected_session is not None
            assert resurrected_session.revoked_at is None
            assert resurrected_device is not None
            assert resurrected_device.revoked_at is None
        assert session_revocation_id == 1
        assert device_revocation_id == 2
        assert len(restored_ledger) == 2

        restore_now = NOW + timedelta(minutes=2)
        async with backend.store.transaction() as tx:
            result = await verify_and_apply_auth_restore(
                tx,
                known_high_water=manifest.revocation_high_water,
                external_revocations=restored_ledger,
                expected_audit_count=manifest.audit_row_count,
                expected_revocation_count=len(restored_ledger),
                now=restore_now,
                trace_id=uuid4(),
                actor="operator",
            )
        assert result.restore_guard_active is False
        assert result.reason is None
        assert result.replayed_revocations == 2
        assert result.appended_revocations == 0
        assert result.revoked_sessions == 1
        assert result.revoked_devices == 1
        assert result.revoked_device_keys == 1

        async with backend.store.transaction() as tx:
            session = await tx.sessions.lock_session(seeded.session1)
            assert session is not None and session.revoked_at is not None
            device = await tx.devices.get_device(seeded.device1)
            assert device is not None
            assert device.trust_state == "revoked"
            assert device.revoked_at is not None
            keys = await tx.devices.list_device_keys(seeded.device1)
            assert keys and all(key.revoked_at is not None for key in keys)
            ledger = await tx.devices.list_revocations(after_id=0, limit=100)
            assert len(ledger) == 2
        events = await _audit_events(backend)
        assert "auth.restore_verified" in events
        assert "auth.restore_guard_activated" not in events


def test_preexisting_restore_guard_reports_active(
    backend_kind: tuple[str, str | None],
) -> None:
    asyncio.run(_preexisting_restore_guard(backend_kind))


async def _preexisting_restore_guard(
    backend_kind: tuple[str, str | None],
) -> None:
    kind, dsn = backend_kind
    async with _open_backend(kind, dsn) as backend:
        seeded = await _seed_baseline(backend.store)
        guard_at = NOW - timedelta(minutes=1)
        async with backend.store.transaction() as tx:
            manifest = await capture_auth_backup_manifest(tx, now=NOW)
            await tx.devices.set_restore_guard(now=guard_at)
        restore_now = NOW + timedelta(minutes=2)
        async with backend.store.transaction() as tx:
            result = await verify_and_apply_auth_restore(
                tx,
                known_high_water=manifest.revocation_high_water,
                external_revocations=[],
                expected_audit_count=manifest.audit_row_count,
                expected_revocation_count=manifest.revocation_count,
                now=restore_now,
                trace_id=uuid4(),
                actor="operator",
            )
        assert result.restore_guard_active is True
        assert result.reason == "restore_guard_active"
        async with backend.store.transaction() as tx:
            assert await is_restore_guard_active(tx)
            meta = await tx.devices.get_auth_meta()
            assert meta.restore_guard_at == guard_at
            assert await tx.sessions.list_sessions(seeded.owner_id) == []
        events = await _audit_events(backend)
        assert "auth.restore_guard_activated" in events
        assert "auth.restore_verified" not in events
