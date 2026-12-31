"""Contract and concurrency tests for normalized auth device operations (#466)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.auth import AuthUnavailable
from pda_persistence.auth_devices import (
    AuthAuditRecord,
    AuthMetaRecord,
    DeviceKeyRevocationMetaOperations,
    MemoryDeviceRevocationOps,
    MemoryDeviceRevocationStore,
    NewDevice,
    NewDeviceKey,
    OwnerRecord,
    PostgresDeviceRevocationOps,
    PostgresDeviceRevocationStore,
    RevocationRecord,
    is_device_trust_active,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.schema import (
    auth_audit,
    auth_meta,
    auth_revocation,
    auth_session,
)

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _at(seconds: int) -> datetime:
    return T0 + timedelta(seconds=seconds)


@asynccontextmanager
async def _open_store(backend: str, dsn: str | None):
    if backend == "memory":
        yield MemoryDeviceRevocationStore(), None
        return
    assert dsn is not None
    await apply_migrations(dsn)
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    try:
        sessions = create_sessionmaker(engine)
        yield PostgresDeviceRevocationStore(sessions), sessions
    finally:
        await engine.dispose()


async def _load_audits(
    backend: str,
    sessions: async_sessionmaker[AsyncSession] | None,
    memory_ops: MemoryDeviceRevocationOps | None,
) -> list[AuthAuditRecord]:
    if backend == "memory":
        assert memory_ops is not None
        return list(memory_ops.audit_records)
    assert sessions is not None
    async with sessions() as session:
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


def _new_device(
    device_id: UUID,
    owner_id: UUID,
    *,
    name: str = "Phone",
    trust_state: str = "pending",
    created_at: datetime = T0,
    trust_established_at: datetime | None = None,
    trust_expires_at: datetime | None = None,
) -> NewDevice:
    return NewDevice(
        id=device_id,
        owner_id=owner_id,
        name=name,
        client_type="browser",
        created_at=created_at,
        trust_state=trust_state,
        trust_established_at=trust_established_at,
        trust_expires_at=trust_expires_at,
        capabilities={"pwa": True},
    )


def _new_key(
    key_pk: UUID,
    device_id: UUID,
    key_id: str,
    *,
    created_at: datetime = T0,
    expires_at: datetime | None = None,
) -> NewDeviceKey:
    return NewDeviceKey(
        id=key_pk,
        device_id=device_id,
        key_id=key_id,
        public_key_jwk={"kty": "EC", "crv": "P-256", "x": "x", "y": "y"},
        created_at=created_at,
        expires_at=expires_at,
    )


async def _exercise_contract(backend: str, dsn: str | None) -> None:
    async with _open_store(backend, dsn) as (store, sessions):
        owner_id = uuid4()
        other_owner_id = uuid4()
        trace_id = uuid4()
        device_id = uuid4()
        revoked_device_id = uuid4()

        async with store.transaction() as ops:
            assert await ops.get_owner() is None
            assert await ops.lock_owner() is None
            assert (
                await ops.create_owner(owner_id, now=T0, display_name="Synthetic Owner")
                is True
            )
            assert await ops.create_owner(uuid4(), now=T0) is False
            owner = await ops.get_owner()
            assert owner == OwnerRecord(
                id=owner_id,
                display_name="Synthetic Owner",
                created_at=T0,
                updated_at=None,
            )
            assert await ops.lock_owner() == owner

            meta = await ops.get_auth_meta()
            assert meta == AuthMetaRecord(
                schema_version=1, revocation_high_water=0, restore_guard_at=None
            )
            await ops.set_restore_guard(now=T0)
            assert (await ops.get_auth_meta()).restore_guard_at == T0
            await ops.clear_restore_guard()
            assert (await ops.get_auth_meta()).restore_guard_at is None

            await ops.append_audit(
                AuthAuditRecord(
                    event="device.registered",
                    outcome="ok",
                    trace_id=trace_id,
                    occurred_at=T0,
                    actor_id=owner_id,
                    session_id=uuid4(),
                    target_id=str(device_id),
                    status_code=200,
                    error_code=None,
                    device_id=device_id,
                    credential_id="cred-1",
                    key_id="key-1",
                    assurance_level=1,
                    reason="synthetic",
                )
            )
            audit_ops = ops

        audits = await _load_audits(
            backend,
            sessions,
            audit_ops if isinstance(audit_ops, MemoryDeviceRevocationOps) else None,
        )
        assert len(audits) == 1
        assert audits[0].event == "device.registered"
        assert audits[0].outcome == "ok"
        assert audits[0].trace_id == trace_id
        assert audits[0].occurred_at == T0
        assert audits[0].actor_id == owner_id
        assert audits[0].device_id == device_id
        assert audits[0].credential_id == "cred-1"
        assert audits[0].key_id == "key-1"
        assert audits[0].assurance_level == 1
        assert audits[0].reason == "synthetic"

        async with store.transaction() as ops:
            first_id = await ops.append_revocation(
                entity_type="device",
                entity_id=device_id,
                reason="lost",
                actor="owner",
                trace_id=trace_id,
                now=_at(1),
            )
            second_id = await ops.append_revocation(
                entity_type="device_key",
                entity_id=uuid4(),
                reason="rotated",
                actor="owner",
                trace_id=trace_id,
                now=_at(2),
            )
            third_id = await ops.append_revocation(
                entity_type="auth_session",
                entity_id=uuid4(),
                reason="logout",
                actor="owner",
                trace_id=trace_id,
                now=_at(3),
            )
            assert (first_id, second_id, third_id) == (1, 2, 3)
            assert await ops.get_revocation_high_water() == 3
            assert (await ops.get_auth_meta()).revocation_high_water == 3

            listed = await ops.list_revocations()
            assert [item.id for item in listed] == [1, 2, 3]
            assert listed[0] == RevocationRecord(
                id=1,
                entity_type="device",
                entity_id=device_id,
                revoked_at=_at(1),
                reason="lost",
                actor="owner",
                trace_id=trace_id,
            )
            page = await ops.list_revocations(after_id=1, limit=1)
            assert [item.id for item in page] == [2]
            assert await ops.list_revocations(after_id=99) == []

        async with store.transaction() as ops:
            assert await ops.get_device(device_id) is None
            assert await ops.lock_device(device_id) is None
            await ops.insert_device(_new_device(device_id, owner_id, name="Phone"))
            inserted = await ops.get_device(device_id)
            assert inserted is not None
            assert inserted.owner_id == owner_id
            assert inserted.name == "Phone"
            assert inserted.client_type == "browser"
            assert inserted.assurance_level == 0
            assert inserted.trust_state == "pending"
            assert inserted.trust_established_at is None
            assert inserted.trust_expires_at is None
            assert inserted.created_at == T0
            assert inserted.last_seen_at is None
            assert inserted.last_proof_at is None
            assert inserted.capabilities == {"pwa": True}
            assert inserted.revoked_at is None
            assert inserted.revoked_reason is None
            assert inserted.version == 1
            assert await ops.lock_device(device_id) == inserted
            assert await ops.list_devices(owner_id) == [inserted]
            assert await ops.list_devices(other_owner_id) == []
            assert not is_device_trust_active(inserted, now=T0)

            # pending -> trusted
            assert (
                await ops.update_device_trust(
                    device_id,
                    trust_state="trusted",
                    assurance_level=1,
                    trust_established_at=T0,
                    trust_expires_at=T0 + timedelta(days=30),
                    now=T0,
                    expected_version=1,
                )
                is True
            )
            trusted = await ops.get_device(device_id)
            assert trusted is not None
            assert trusted.trust_state == "trusted"
            assert trusted.assurance_level == 1
            assert trusted.trust_established_at == T0
            assert trusted.trust_expires_at == T0 + timedelta(days=30)
            assert trusted.version == 2
            assert is_device_trust_active(trusted, now=_at(1))
            assert not is_device_trust_active(trusted, now=T0 + timedelta(days=30))
            assert not is_device_trust_active(trusted, now=T0 + timedelta(days=31))
            # stale version fails
            assert (
                await ops.update_device_trust(
                    device_id,
                    trust_state="expired",
                    assurance_level=1,
                    trust_established_at=T0,
                    trust_expires_at=T0 + timedelta(days=30),
                    now=_at(2),
                    expected_version=1,
                )
                is False
            )
            # trusted -> pending is not allowed
            assert (
                await ops.update_device_trust(
                    device_id,
                    trust_state="pending",
                    assurance_level=1,
                    trust_established_at=None,
                    trust_expires_at=None,
                    now=_at(2),
                    expected_version=2,
                )
                is False
            )
            # trusted -> trusted is not an allowed transition
            assert (
                await ops.update_device_trust(
                    device_id,
                    trust_state="trusted",
                    assurance_level=1,
                    trust_established_at=T0,
                    trust_expires_at=T0 + timedelta(days=30),
                    now=_at(2),
                    expected_version=2,
                )
                is False
            )
            # trusted -> expired
            assert (
                await ops.update_device_trust(
                    device_id,
                    trust_state="expired",
                    assurance_level=1,
                    trust_established_at=T0,
                    trust_expires_at=T0 + timedelta(days=30),
                    now=_at(3),
                    expected_version=2,
                )
                is True
            )
            expired = await ops.get_device(device_id)
            assert expired is not None
            assert expired.trust_state == "expired"
            assert expired.version == 3
            assert not is_device_trust_active(expired, now=_at(3))
            # expired -> trusted (renewal)
            renewed_established = _at(10)
            renewed_expires = renewed_established + timedelta(days=180)
            assert (
                await ops.update_device_trust(
                    device_id,
                    trust_state="trusted",
                    assurance_level=2,
                    trust_established_at=renewed_established,
                    trust_expires_at=renewed_expires,
                    now=renewed_established,
                    expected_version=3,
                )
                is True
            )
            renewed = await ops.get_device(device_id)
            assert renewed is not None
            assert renewed.trust_state == "trusted"
            assert renewed.assurance_level == 2
            assert renewed.version == 4
            assert is_device_trust_active(renewed, now=renewed_established)

            # rename increments version
            assert (
                await ops.rename_device(device_id, name="Renamed", now=_at(11)) is True
            )
            renamed = await ops.get_device(device_id)
            assert renamed is not None
            assert renamed.name == "Renamed"
            assert renamed.version == 5
            assert (
                await ops.rename_device(uuid4(), name="Missing", now=_at(11)) is False
            )

            # throttled seen/proof updates
            assert (
                await ops.record_device_seen(
                    device_id, now=_at(20), min_interval_seconds=60
                )
                is True
            )
            assert (
                await ops.record_device_seen(
                    device_id, now=_at(40), min_interval_seconds=60
                )
                is False
            )
            assert (
                await ops.record_device_seen(
                    device_id, now=_at(81), min_interval_seconds=60
                )
                is True
            )
            seen = await ops.get_device(device_id)
            assert seen is not None and seen.last_seen_at == _at(81)

            assert (
                await ops.record_device_proof(
                    device_id, now=_at(20), min_interval_seconds=60
                )
                is True
            )
            assert (
                await ops.record_device_proof(
                    device_id, now=_at(40), min_interval_seconds=60
                )
                is False
            )
            assert (
                await ops.record_device_proof(
                    device_id, now=_at(82), min_interval_seconds=60
                )
                is True
            )
            proof = await ops.get_device(device_id)
            assert proof is not None and proof.last_proof_at == _at(82)

            # second device gets revoked; revoked is terminal
            await ops.insert_device(
                _new_device(
                    revoked_device_id,
                    owner_id,
                    name="Tablet",
                    trust_state="trusted",
                    created_at=_at(1),
                    trust_established_at=_at(1),
                    trust_expires_at=_at(1) + timedelta(days=30),
                )
            )
            before_revoke = await ops.get_device(revoked_device_id)
            assert before_revoke is not None
            assert (
                await ops.mark_device_revoked(
                    revoked_device_id, reason="lost", now=_at(100)
                )
                is True
            )
            revoked = await ops.get_device(revoked_device_id)
            assert revoked is not None
            assert revoked.trust_state == "revoked"
            assert revoked.revoked_at == _at(100)
            assert revoked.revoked_reason == "lost"
            assert revoked.version == before_revoke.version + 1
            assert not is_device_trust_active(revoked, now=_at(100))
            assert (
                await ops.mark_device_revoked(
                    revoked_device_id, reason="again", now=_at(101)
                )
                is False
            )
            for target in ("trusted", "expired", "pending", "revoked"):
                assert (
                    await ops.update_device_trust(
                        revoked_device_id,
                        trust_state=target,
                        assurance_level=1,
                        trust_established_at=_at(102),
                        trust_expires_at=_at(102) + timedelta(days=30),
                        now=_at(102),
                        expected_version=revoked.version,
                    )
                    is False
                )
            assert (
                await ops.rename_device(revoked_device_id, name="Nope", now=_at(103))
                is False
            )
            assert (
                await ops.record_device_seen(
                    revoked_device_id,
                    now=_at(103),
                    min_interval_seconds=0,
                )
                is False
            )
            assert (
                await ops.record_device_proof(
                    revoked_device_id,
                    now=_at(103),
                    min_interval_seconds=0,
                )
                is False
            )

        # Device keys
        key_device_id = uuid4()
        old_key_pk = uuid4()
        new_key_pk = uuid4()
        old_key_expires = T0 + timedelta(days=90)
        async with store.transaction() as ops:
            await ops.insert_device(
                _new_device(
                    key_device_id,
                    owner_id,
                    name="Laptop",
                    trust_state="trusted",
                    created_at=_at(1),
                    trust_established_at=_at(1),
                    trust_expires_at=_at(1) + timedelta(days=30),
                )
            )
            assert (
                await ops.insert_device_key(
                    _new_key(
                        old_key_pk,
                        key_device_id,
                        "old-key",
                        created_at=_at(1),
                        expires_at=old_key_expires,
                    )
                )
                is True
            )
            assert (
                await ops.insert_device_key(
                    _new_key(
                        uuid4(),
                        key_device_id,
                        "old-key",
                        created_at=_at(2),
                    )
                )
                is False
            )
            old_key = await ops.get_device_key_by_key_id("old-key")
            assert old_key is not None
            assert old_key.id == old_key_pk
            assert old_key.device_id == key_device_id
            assert old_key.algorithm == "ES256"
            assert old_key.protection == "unknown"
            assert old_key.created_at == _at(1)
            assert old_key.expires_at == old_key_expires
            assert old_key.last_used_at is None
            assert old_key.rotated_from_key_id is None
            assert old_key.retired_at is None
            assert old_key.revoked_at is None
            assert old_key.revoked_reason is None
            assert await ops.get_device_key_by_key_id("missing") is None
            assert await ops.lock_device_key(old_key_pk) == old_key
            assert await ops.lock_device_key(uuid4()) is None
            assert await ops.list_device_keys(key_device_id) == [old_key]
            assert await ops.list_device_keys(key_device_id, active_only=True) == [
                old_key
            ]

            # throttled key use
            assert (
                await ops.record_device_key_use(
                    old_key_pk, now=_at(30), min_interval_seconds=60
                )
                is True
            )
            assert (
                await ops.record_device_key_use(
                    old_key_pk, now=_at(50), min_interval_seconds=60
                )
                is False
            )
            assert (
                await ops.record_device_key_use(
                    old_key_pk, now=_at(91), min_interval_seconds=60
                )
                is True
            )
            used_key = await ops.lock_device_key(old_key_pk)
            assert used_key is not None and used_key.last_used_at == _at(91)

            # rotate: grace expiry is earlier than existing expiry -> grace wins
            grace = _at(120)
            assert (
                await ops.rotate_device_key(
                    old_key_pk=old_key_pk,
                    new_key=_new_key(
                        new_key_pk,
                        key_device_id,
                        "new-key",
                        created_at=_at(100),
                        expires_at=T0 + timedelta(days=180),
                    ),
                    now=_at(100),
                    grace_expires_at=grace,
                )
                is True
            )
            retired = await ops.lock_device_key(old_key_pk)
            assert retired is not None
            assert retired.retired_at == _at(100)
            assert retired.expires_at == min(old_key_expires, grace) == grace
            rotated = await ops.get_device_key_by_key_id("new-key")
            assert rotated is not None
            assert rotated.id == new_key_pk
            assert rotated.rotated_from_key_id == old_key_pk
            assert rotated.retired_at is None
            assert await ops.list_device_keys(key_device_id, active_only=True) == [
                rotated
            ]
            # rotating a retired key fails
            assert (
                await ops.rotate_device_key(
                    old_key_pk=old_key_pk,
                    new_key=_new_key(
                        uuid4(),
                        key_device_id,
                        "new-key-2",
                        created_at=_at(110),
                    ),
                    now=_at(110),
                    grace_expires_at=_at(170),
                )
                is False
            )
            # duplicate key_id during rotation fails without retiring source
            duplicate_old_pk = uuid4()
            assert (
                await ops.insert_device_key(
                    _new_key(
                        duplicate_old_pk,
                        key_device_id,
                        "duplicate-old",
                        created_at=_at(111),
                        expires_at=T0 + timedelta(days=30),
                    )
                )
                is True
            )
            assert (
                await ops.rotate_device_key(
                    old_key_pk=duplicate_old_pk,
                    new_key=_new_key(
                        uuid4(),
                        key_device_id,
                        "new-key",
                        created_at=_at(112),
                    ),
                    now=_at(112),
                    grace_expires_at=_at(172),
                )
                is False
            )
            still_active = await ops.lock_device_key(duplicate_old_pk)
            assert still_active is not None
            assert still_active.retired_at is None

            # rotate from key whose device is revoked fails
            revoked_key_device = uuid4()
            revoked_key_pk = uuid4()
            await ops.insert_device(
                _new_device(
                    revoked_key_device,
                    owner_id,
                    name="Revoked key device",
                    created_at=_at(2),
                )
            )
            assert (
                await ops.insert_device_key(
                    _new_key(
                        revoked_key_pk,
                        revoked_key_device,
                        "revoked-device-key",
                        created_at=_at(2),
                    )
                )
                is True
            )
            assert (
                await ops.mark_device_revoked(
                    revoked_key_device, reason="lost", now=_at(3)
                )
                is True
            )
            assert (
                await ops.rotate_device_key(
                    old_key_pk=revoked_key_pk,
                    new_key=_new_key(
                        uuid4(),
                        revoked_key_device,
                        "revoked-device-new-key",
                        created_at=_at(4),
                    ),
                    now=_at(4),
                    grace_expires_at=_at(64),
                )
                is False
            )

            # revoke a single key
            assert (
                await ops.revoke_device_key(
                    new_key_pk, reason="compromised", now=_at(130)
                )
                is True
            )
            assert (
                await ops.revoke_device_key(new_key_pk, reason="again", now=_at(131))
                is False
            )
            revoked_key = await ops.lock_device_key(new_key_pk)
            assert revoked_key is not None
            assert revoked_key.revoked_at == _at(130)
            assert revoked_key.revoked_reason == "compromised"
            assert (
                await ops.record_device_key_use(
                    new_key_pk, now=_at(200), min_interval_seconds=0
                )
                is False
            )
            active_after_revoke = await ops.list_device_keys(
                key_device_id, active_only=True
            )
            assert [item.id for item in active_after_revoke] == [duplicate_old_pk]
            bulk_revoked = await ops.revoke_device_keys(
                key_device_id, reason="bulk", now=_at(140)
            )
            assert set(bulk_revoked) == {old_key_pk, duplicate_old_pk}
            remaining = await ops.lock_device_key(duplicate_old_pk)
            assert remaining is not None
            assert remaining.revoked_at == _at(140)
            assert remaining.revoked_reason == "bulk"
            assert await ops.list_device_keys(key_device_id, active_only=True) == []

        # bulk revoke returns only keys which were not already revoked
        bulk_device = uuid4()
        first_key = uuid4()
        second_key = uuid4()
        async with store.transaction() as ops:
            await ops.insert_device(
                _new_device(bulk_device, owner_id, name="Bulk", created_at=_at(5))
            )
            await ops.insert_device_key(
                _new_key(first_key, bulk_device, "bulk-1", created_at=_at(5))
            )
            await ops.insert_device_key(
                _new_key(second_key, bulk_device, "bulk-2", created_at=_at(6))
            )
            assert (
                await ops.revoke_device_key(first_key, reason="single", now=_at(150))
                is True
            )
            revoked_ids = await ops.revoke_device_keys(
                bulk_device, reason="bulk", now=_at(151)
            )
            assert revoked_ids == [second_key]
            assert (
                await ops.revoke_device_keys(bulk_device, reason="again", now=_at(152))
                == []
            )
            keys = await ops.list_device_keys(bulk_device)
            assert {item.id for item in keys} == {first_key, second_key}
            assert all(item.revoked_at is not None for item in keys)


@pytest.mark.parametrize("backend", ["memory", "postgres"])
def test_device_revocation_meta_contract(backend: str, request: Any) -> None:
    dsn = request.getfixturevalue("postgres_dsn") if backend == "postgres" else None
    asyncio.run(_exercise_contract(backend, dsn))


def test_revocation_ledger_has_no_update_or_delete_operations() -> None:
    for ops_type in (PostgresDeviceRevocationOps, MemoryDeviceRevocationOps):
        for name in dir(ops_type):
            if "revocation" not in name:
                continue
            lowered = name.lower()
            assert "update" not in lowered
            assert "delete" not in lowered
            assert "remove" not in lowered
            assert "edit" not in lowered
        for forbidden in (
            "update_revocation",
            "delete_revocation",
            "remove_revocation",
            "update_revocations",
            "delete_revocations",
        ):
            assert not hasattr(ops_type, forbidden)


def test_protocol_surface_matches_implementation() -> None:
    protocol_names = {
        name
        for name in dir(DeviceKeyRevocationMetaOperations)
        if not name.startswith("_")
    }
    assert protocol_names
    for ops_type in (PostgresDeviceRevocationOps, MemoryDeviceRevocationOps):
        for name in protocol_names:
            assert hasattr(ops_type, name)


def test_memory_missing_auth_meta_is_fail_closed() -> None:
    async def exercise() -> None:
        ops = MemoryDeviceRevocationOps(seed_meta=False)
        with pytest.raises(AuthUnavailable):
            await ops.get_auth_meta()
        with pytest.raises(AuthUnavailable):
            await ops.get_revocation_high_water()
        with pytest.raises(AuthUnavailable):
            await ops.set_restore_guard(now=T0)
        with pytest.raises(AuthUnavailable):
            await ops.clear_restore_guard()
        with pytest.raises(AuthUnavailable):
            await ops.append_revocation(
                entity_type="device",
                entity_id=uuid4(),
                reason="lost",
                actor="owner",
                trace_id=uuid4(),
                now=T0,
            )

        store = MemoryDeviceRevocationStore(seed_meta=False)
        with pytest.raises(AuthUnavailable):
            async with store.transaction() as tx_ops:
                await tx_ops.get_auth_meta()

    asyncio.run(exercise())


def test_postgres_missing_auth_meta_is_fail_closed(postgres_dsn: str) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0
        )
        try:
            sessions = create_sessionmaker(engine)
            async with sessions() as session, session.begin():
                await session.execute(delete(auth_meta))
            store = PostgresDeviceRevocationStore(sessions)
            with pytest.raises(AuthUnavailable):
                async with store.transaction() as ops:
                    await ops.get_auth_meta()
            with pytest.raises(AuthUnavailable):
                async with store.transaction() as ops:
                    await ops.append_revocation(
                        entity_type="device",
                        entity_id=uuid4(),
                        reason="lost",
                        actor="owner",
                        trace_id=uuid4(),
                        now=T0,
                    )
            async with sessions() as session:
                count = (
                    (await session.execute(select(auth_revocation))).mappings().all()
                )
                assert count == []
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_memory_transaction_rolls_back_on_exception() -> None:
    async def exercise() -> None:
        store = MemoryDeviceRevocationStore()
        owner_id = uuid4()
        device_id = uuid4()
        async with store.transaction() as ops:
            await ops.create_owner(owner_id, now=T0)
            await ops.insert_device(_new_device(device_id, owner_id))

        with pytest.raises(RuntimeError):
            async with store.transaction() as ops:
                await ops.append_revocation(
                    entity_type="device",
                    entity_id=device_id,
                    reason="lost",
                    actor="owner",
                    trace_id=uuid4(),
                    now=T0,
                )
                await ops.mark_device_revoked(device_id, reason="lost", now=T0)
                await ops.set_restore_guard(now=T0)
                raise RuntimeError("rollback")

        async with store.transaction() as ops:
            assert await ops.get_revocation_high_water() == 0
            assert await ops.list_revocations() == []
            assert (await ops.get_auth_meta()).restore_guard_at is None
            device = await ops.get_device(device_id)
            assert device is not None
            assert device.trust_state == "pending"
            assert device.revoked_at is None

    asyncio.run(exercise())


async def _prepare_postgres(
    dsn: str,
) -> tuple[Any, async_sessionmaker[AsyncSession]]:
    await apply_migrations(dsn)
    engine = create_engine(dsn, pool_size=4, pool_timeout=3.0, command_timeout=3.0)
    return engine, create_sessionmaker(engine)


def test_postgres_concurrent_revocation_blocks_session_reissue(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_concurrent_revocation(postgres_dsn))


def test_postgres_append_revocation_locks_auth_meta_before_insert(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_append_revocation_lock(postgres_dsn))


async def _exercise_append_revocation_lock(dsn: str) -> None:
    engine, sessions = await _prepare_postgres(dsn)
    try:
        store = PostgresDeviceRevocationStore(sessions)
        locked = asyncio.Event()
        release = asyncio.Event()

        async def hold_meta_lock() -> bool:
            async with sessions() as session, session.begin():
                await session.execute(
                    select(auth_meta.c.singleton)
                    .where(auth_meta.c.singleton.is_(True))
                    .with_for_update()
                )
                locked.set()
                await release.wait()
                row = (
                    await session.execute(
                        text("SELECT is_called FROM auth_revocation_id_seq")
                    )
                ).one()
                return bool(row[0])

        async def append() -> int:
            async with store.transaction() as ops:
                return await ops.append_revocation(
                    entity_type="device",
                    entity_id=uuid4(),
                    reason="lost",
                    actor="owner",
                    trace_id=uuid4(),
                    now=T0,
                )

        holder = asyncio.create_task(hold_meta_lock())
        await asyncio.wait_for(locked.wait(), timeout=5)
        appender = asyncio.create_task(append())
        await asyncio.sleep(0.2)
        assert not appender.done()
        release.set()
        is_called_before_release = await asyncio.wait_for(holder, timeout=5)
        assert is_called_before_release is False
        revocation_id = await asyncio.wait_for(appender, timeout=5)
        assert revocation_id == 1
        async with store.transaction() as ops:
            assert await ops.get_revocation_high_water() == 1
            listed = await ops.list_revocations()
            assert [item.id for item in listed] == [1]
    finally:
        await engine.dispose()


async def _exercise_concurrent_revocation(dsn: str) -> None:
    engine, sessions = await _prepare_postgres(dsn)
    try:
        store = PostgresDeviceRevocationStore(sessions)
        owner_id = uuid4()
        device_id = uuid4()
        now = T0
        async with store.transaction() as ops:
            assert await ops.create_owner(owner_id, now=now)
            await ops.insert_device(_new_device(device_id, owner_id, name="Phone"))
            assert (
                await ops.update_device_trust(
                    device_id,
                    trust_state="trusted",
                    assurance_level=1,
                    trust_established_at=now,
                    trust_expires_at=now + timedelta(days=30),
                    now=now,
                    expected_version=1,
                )
                is True
            )

        locked = asyncio.Event()
        revoke_at = now + timedelta(seconds=1)

        async def revoke() -> bool:
            async with sessions() as session, session.begin():
                ops = PostgresDeviceRevocationOps(session)
                assert await ops.lock_device(device_id) is not None
                locked.set()
                await asyncio.sleep(0.2)
                return await ops.mark_device_revoked(
                    device_id, reason="lost", now=revoke_at
                )

        async def reissue() -> bool:
            await locked.wait()
            async with sessions() as session, session.begin():
                ops = PostgresDeviceRevocationOps(session)
                device = await ops.lock_device(device_id)
                if device is None or not is_device_trust_active(device, now=revoke_at):
                    return False
                await session.execute(
                    auth_session.insert().values(
                        id=uuid4(),
                        owner_id=owner_id,
                        device_id=device_id,
                        auth_method="device_renewal",
                        binding_level=1,
                        issued_at=revoke_at,
                        last_activity_at=revoke_at,
                        absolute_expires_at=revoke_at + timedelta(hours=1),
                        recovery=False,
                        version=1,
                    )
                )
                return True

        revoked, renewed = await asyncio.wait_for(
            asyncio.gather(revoke(), reissue()), timeout=10
        )
        assert revoked is True
        assert renewed is False
        async with sessions() as session:
            rows = (
                (
                    await session.execute(
                        select(auth_session).where(
                            auth_session.c.device_id == device_id
                        )
                    )
                )
                .mappings()
                .all()
            )
            assert rows == []
        async with store.transaction() as ops:
            stored = await ops.get_device(device_id)
            assert stored is not None
            assert stored.trust_state == "revoked"
            assert stored.revoked_at == revoke_at
    finally:
        await engine.dispose()


def test_postgres_concurrent_rotate_only_one_succeeds(postgres_dsn: str) -> None:
    asyncio.run(_exercise_concurrent_rotate(postgres_dsn))


async def _exercise_concurrent_rotate(dsn: str) -> None:
    engine, sessions = await _prepare_postgres(dsn)
    try:
        store = PostgresDeviceRevocationStore(sessions)
        owner_id = uuid4()
        device_id = uuid4()
        old_key_pk = uuid4()
        now = T0
        rotate_at = now + timedelta(seconds=1)
        grace = now + timedelta(seconds=61)
        async with store.transaction() as ops:
            assert await ops.create_owner(owner_id, now=now)
            await ops.insert_device(_new_device(device_id, owner_id, name="Laptop"))
            assert (
                await ops.update_device_trust(
                    device_id,
                    trust_state="trusted",
                    assurance_level=1,
                    trust_established_at=now,
                    trust_expires_at=now + timedelta(days=30),
                    now=now,
                    expected_version=1,
                )
                is True
            )
            assert (
                await ops.insert_device_key(
                    _new_key(
                        old_key_pk,
                        device_id,
                        "old-key",
                        created_at=now,
                        expires_at=now + timedelta(days=90),
                    )
                )
                is True
            )

        async def rotate(index: int) -> bool:
            new_key = _new_key(
                uuid4(),
                device_id,
                f"new-key-{index}",
                created_at=rotate_at,
                expires_at=now + timedelta(days=180),
            )
            async with store.transaction() as ops:
                return await ops.rotate_device_key(
                    old_key_pk=old_key_pk,
                    new_key=new_key,
                    now=rotate_at,
                    grace_expires_at=grace,
                )

        results = await asyncio.wait_for(
            asyncio.gather(rotate(0), rotate(1)), timeout=10
        )
        assert sorted(results) == [False, True]
        async with store.transaction() as ops:
            old_key = await ops.lock_device_key(old_key_pk)
            assert old_key is not None
            assert old_key.retired_at == rotate_at
            assert old_key.expires_at == grace
            active = await ops.list_device_keys(device_id, active_only=True)
            assert len(active) == 1
            assert active[0].key_id in {"new-key-0", "new-key-1"}
            assert active[0].rotated_from_key_id == old_key_pk
            all_keys = await ops.list_device_keys(device_id)
            assert len(all_keys) == 2
    finally:
        await engine.dispose()
