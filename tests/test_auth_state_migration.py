"""Idempotent auth_state JSONB migration tests (issue #463)."""

from __future__ import annotations

import asyncio
import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest
from alembic import command
from cryptography.hazmat.primitives.asymmetric import ec
from fido2 import cbor
from fido2.cose import ES256
from fido2.utils import websafe_encode
from fido2.webauthn import AttestedCredentialData
from pydantic import JsonValue
from sqlalchemy import inspect, text

from pda_persistence.alembic_runner import (
    apply_migrations,
    head_revision,
    migration_config,
)
from pda_persistence.auth_migration import (
    AuthMigrationError,
    auth_state,
    migrate_auth_state_to_normalized,
)
from pda_persistence.auth_store import PostgresNormalizedAuthStore
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.tools import MemoryToolStore
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    Principal,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolRegistry,
    Trace,
)

NOW = datetime(2026, 12, 31, 12, 0, tzinfo=UTC)
TRACE_ID = uuid5(NAMESPACE_URL, "pda:auth_migration:0047")
PRE_MIGRATION_REVISION = "9f3b7c2e5a81"


def _upgrade_to(sync_connection, revision: str) -> None:
    cfg = migration_config()
    cfg.attributes["connection"] = sync_connection
    command.upgrade(cfg, revision)


def _downgrade_to(sync_connection, revision: str) -> None:
    cfg = migration_config()
    cfg.attributes["connection"] = sync_connection
    command.downgrade(cfg, revision)


async def _prepare_legacy_schema(engine) -> None:
    async with engine.connect() as connection:
        await connection.run_sync(
            lambda sync: _upgrade_to(sync, PRE_MIGRATION_REVISION)
        )
        await connection.commit()
AUDIT_COLUMNS = (
    "id",
    "event",
    "outcome",
    "trace_id",
    "occurred_at",
    "actor_id",
    "session_id",
    "target_id",
    "status_code",
    "error_code",
    "device_id",
    "credential_id",
    "key_id",
    "assurance_level",
    "reason",
)


def _make_credential(
    *, label: str, flags: int, counter: int, revoked: bool
) -> tuple[str, dict[str, object], dict[str, object]]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    credential_id = secrets.token_bytes(32)
    aaguid = bytes.fromhex("00112233445566778899aabbccddeeff")
    attested = AttestedCredentialData.create(
        aaguid,
        credential_id,
        ES256.from_cryptography_key(private_key.public_key()),
    )
    raw = bytes(attested)
    key = websafe_encode(credential_id)
    cose = raw[18 + len(credential_id) :]
    entry: dict[str, object] = {
        "id": key,
        "data": websafe_encode(raw),
        "counter": counter,
        "flags": flags,
        "label": label,
        "revoked": revoked,
    }
    expected: dict[str, object] = {
        "id": uuid5(NAMESPACE_URL, f"pda:passkey_credential:{key}"),
        "credential_id": key,
        "public_key": cose,
        "aaguid": UUID(bytes=aaguid),
        "sign_count": counter,
        "flags": flags,
        "label": label,
        "revoked": revoked,
    }
    return key, entry, expected


async def _audit_rows(connection) -> list[tuple[object, ...]]:
    columns = ", ".join(AUDIT_COLUMNS)
    rows = await connection.execute(
        text(f"SELECT {columns} FROM auth_audit ORDER BY id")
    )
    return [tuple(row) for row in rows.all()]


async def _insert_existing_audit(connection, actor_id: UUID) -> None:
    await connection.execute(
        text(
            "INSERT INTO auth_audit "
            "(event, outcome, trace_id, occurred_at, actor_id, target_id, "
            "status_code, reason) "
            "VALUES ('login', 'ok', :trace, :at, :actor, 'owner', 200, 'existing')"
        ),
        {
            "trace": uuid4(),
            "at": NOW - timedelta(days=1),
            "actor": actor_id,
        },
    )


async def _assert_rollback_state(
    engine,
    *,
    before_state: dict[str, object],
    before_audit: list[tuple[object, ...]],
) -> None:
    async with engine.connect() as connection:
        tables = await connection.run_sync(
            lambda sync: set(inspect(sync).get_table_names())
        )
        assert "auth_state" in tables
        state = (
            await connection.execute(text("SELECT state FROM auth_state"))
        ).scalar_one()
        assert state == before_state
        assert await _audit_rows(connection) == before_audit
        for table in (
            "owner",
            "passkey_credential",
            "recovery_code",
            "setup_token",
            "auth_session",
            "session_token",
            "auth_challenge",
            "auth_attempt",
            "device",
            "device_key",
            "auth_revocation",
        ):
            count = (
                await connection.execute(text(f"SELECT count(*) FROM {table}"))
            ).scalar_one()
            assert count == 0, table
        meta = (
            await connection.execute(
                text(
                    "SELECT singleton, schema_version, revocation_high_water, "
                    "restore_guard_at FROM auth_meta"
                )
            )
        ).one()
        assert meta.singleton is True
        assert meta.schema_version == 1
        assert meta.revocation_high_water == 0
        assert meta.restore_guard_at is None


def test_migration_preserves_owner_credentials_recovery_and_audit(
    postgres_dsn: str,
) -> None:
    asyncio.run(_exercise_main(postgres_dsn))


async def _exercise_main(dsn: str) -> None:
    engine = create_engine(dsn)
    try:
        await _prepare_legacy_schema(engine)
        owner_id = uuid4()
        pending_owner_id = uuid4()
        active_key, active_entry, active_expected = _make_credential(
            label="Laptop Passkey", flags=0x1D, counter=7, revoked=False
        )
        revoked_key, revoked_entry, revoked_expected = _make_credential(
            label="Old Phone Passkey", flags=0, counter=2, revoked=True
        )
        setup_hash = "f0e1d2c3b4a59687" * 4
        valid_one: dict[str, Any] = {
            "salt": "0011223344556677" * 2,
            "digest": "pbkdf2_sha256$100000$" + "a1b2c3d4e5f60718" * 4,
            "expires": NOW.timestamp() + 3600,
            "used": False,
        }
        valid_two: dict[str, Any] = {
            "salt": "8899aabbccddeeff" * 2,
            "digest": "pbkdf2_sha256$100000$" + "1a2b3c4d5e6f7081" * 4,
            "expires": NOW.timestamp() + 7200,
            "used": False,
        }
        used: dict[str, Any] = {
            "salt": "13579bdf2468ace0" * 2,
            "digest": "pbkdf2_sha256$100000$" + "2b3c4d5e6f708192" * 4,
            "expires": NOW.timestamp() + 3600,
            "used": True,
        }
        expired: dict[str, Any] = {
            "salt": "0eca8642fdb97531" * 2,
            "digest": "pbkdf2_sha256$100000$" + "3c4d5e6f708192a3" * 4,
            "expires": NOW.timestamp() - 60,
            "used": False,
        }
        session_one = "0123456789abcdef" * 4
        session_two = "fedcba9876543210" * 4
        challenge_one = "1122334455667788" * 4
        challenge_two = "8877665544332211" * 4
        state: dict[str, object] = {
            "schema_version": 1,
            "owner_id": str(owner_id),
            "pending_owner_id": str(pending_owner_id),
            "setup_hash": setup_hash,
            "setup_expires": NOW.timestamp() + 600,
            "credentials": {
                active_key: active_entry,
                revoked_key: revoked_entry,
            },
            "sessions": {
                session_one: {
                    "id": str(uuid4()),
                    "secret_hash": session_one,
                    "csrf_hash": "abcdef0123456789" * 4,
                    "credential_id": active_key,
                    "issued": NOW.timestamp() - 100,
                    "seen": NOW.timestamp() - 10,
                    "expires": NOW.timestamp() + 3600,
                    "verified": NOW.timestamp() - 100,
                    "revoked": False,
                    "recovery": False,
                },
                session_two: {
                    "id": str(uuid4()),
                    "secret_hash": session_two,
                    "csrf_hash": "9876543210fedcba" * 4,
                    "credential_id": active_key,
                    "issued": NOW.timestamp() - 50,
                    "seen": NOW.timestamp() - 5,
                    "expires": NOW.timestamp() + 3600,
                    "verified": NOW.timestamp() - 50,
                    "revoked": False,
                    "recovery": False,
                },
            },
            "challenges": {
                challenge_one: {
                    "purpose": "login",
                    "state": {"challenge": "synthetic"},
                    "expires": NOW.timestamp() + 120,
                    "binding": session_one,
                },
                challenge_two: {
                    "purpose": "register",
                    "state": {"challenge": "synthetic-two"},
                    "expires": NOW.timestamp() + 120,
                    "binding": session_two,
                },
            },
            "recovery": [valid_one, valid_two, used, expired],
            "attempts": {
                "auth": [NOW.timestamp() - 5, NOW.timestamp() - 1],
                "api": [NOW.timestamp() - 2],
            },
        }

        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE auth_state SET state = CAST(:state AS jsonb) "
                    "WHERE singleton = true"
                ),
                {"state": json.dumps(state)},
            )
            await _insert_existing_audit(connection, owner_id)

        async with engine.connect() as connection:
            before_audit = await _audit_rows(connection)

        async with engine.begin() as connection:
            report = await connection.run_sync(
                lambda sync: migrate_auth_state_to_normalized(sync, now=NOW)
            )

        assert report.already_migrated is False
        assert report.owner_id == owner_id
        assert report.credentials == 2
        assert report.recovery_codes == 2
        assert report.setup_tokens == 0
        assert report.discarded_sessions == 2
        assert report.discarded_challenges == 2
        assert report.discarded_attempts == 3
        assert report.audit_inserted is True

        async with engine.connect() as connection:
            tables = await connection.run_sync(
                lambda sync: set(inspect(sync).get_table_names())
            )
            assert "auth_state" not in tables

            owner_row = (
                await connection.execute(
                    text(
                        "SELECT id, singleton, created_at, display_name, "
                        "updated_at, event_sequence FROM owner"
                    )
                )
            ).one()
            assert owner_row.id == owner_id
            assert owner_row.singleton is True
            assert owner_row.created_at == NOW
            assert owner_row.display_name is None
            assert owner_row.updated_at == NOW
            assert owner_row.event_sequence == 0

            credentials = (
                (
                    await connection.execute(
                        text(
                            "SELECT id, owner_id, credential_id, public_key, aaguid, "
                            "transports, sign_count, flags, backup_eligible, "
                            "backup_state, label, created_at, last_used_at, "
                            "revoked_at, revoked_reason FROM passkey_credential "
                            "ORDER BY credential_id"
                        )
                    )
                )
                .mappings()
                .all()
            )
            assert len(credentials) == 2
            by_credential = {row["credential_id"]: row for row in credentials}
            active_row = by_credential[active_key]
            assert active_row["id"] == active_expected["id"]
            assert active_row["owner_id"] == owner_id
            assert bytes(active_row["public_key"]) == active_expected["public_key"]
            assert active_row["aaguid"] == active_expected["aaguid"]
            assert active_row["transports"] == []
            assert active_row["sign_count"] == 7
            assert active_row["flags"] == 0x1D
            assert active_row["backup_eligible"] is True
            assert active_row["backup_state"] is True
            assert active_row["label"] == "Laptop Passkey"
            assert active_row["created_at"] == NOW
            assert active_row["last_used_at"] is None
            assert active_row["revoked_at"] is None
            assert active_row["revoked_reason"] is None
            decoded_public_key = cbor.decode(bytes(active_row["public_key"]))
            assert isinstance(decoded_public_key, dict)
            assert -4 not in decoded_public_key

            revoked_row = by_credential[revoked_key]
            assert revoked_row["id"] == revoked_expected["id"]
            assert bytes(revoked_row["public_key"]) == revoked_expected["public_key"]
            assert revoked_row["sign_count"] == 2
            assert revoked_row["flags"] == 0
            assert revoked_row["backup_eligible"] is None
            assert revoked_row["backup_state"] is None
            assert revoked_row["label"] == "Old Phone Passkey"
            assert revoked_row["revoked_at"] == NOW
            assert revoked_row["revoked_reason"] == "legacy_revoked"

            recovery = (
                (
                    await connection.execute(
                        text(
                            "SELECT id, owner_id, generation, salt, digest, created_at, "
                            "expires_at, used_at, revoked_at FROM recovery_code "
                            "ORDER BY id"
                        )
                    )
                )
                .mappings()
                .all()
            )
            assert len(recovery) == 2
            expected_recovery = {
                uuid5(
                    NAMESPACE_URL,
                    f"pda:recovery_code:{owner_id}:0:{valid_one['salt']}:"
                    f"{valid_one['digest']}",
                ): valid_one,
                uuid5(
                    NAMESPACE_URL,
                    f"pda:recovery_code:{owner_id}:1:{valid_two['salt']}:"
                    f"{valid_two['digest']}",
                ): valid_two,
            }
            assert {row["id"] for row in recovery} == set(expected_recovery)
            for row in recovery:
                source = expected_recovery[row["id"]]
                assert row["owner_id"] == owner_id
                assert row["generation"] == 1
                assert row["salt"] == source["salt"]
                assert row["digest"] == source["digest"]
                assert row["created_at"] == NOW
                assert row["expires_at"] == datetime.fromtimestamp(
                    source["expires"], tz=UTC
                )
                assert row["used_at"] is None
                assert row["revoked_at"] is None

            setup_count = (
                await connection.execute(text("SELECT count(*) FROM setup_token"))
            ).scalar_one()
            assert setup_count == 0
            for table in (
                "auth_session",
                "session_token",
                "auth_challenge",
                "auth_attempt",
                "device",
                "device_key",
                "auth_revocation",
            ):
                count = (
                    await connection.execute(text(f"SELECT count(*) FROM {table}"))
                ).scalar_one()
                assert count == 0, table

            meta = (
                await connection.execute(
                    text(
                        "SELECT singleton, schema_version, revocation_high_water, "
                        "restore_guard_at FROM auth_meta"
                    )
                )
            ).one()
            assert meta.singleton is True
            assert meta.schema_version == 1
            assert meta.revocation_high_water == 0
            assert meta.restore_guard_at is None

            after_audit = await _audit_rows(connection)
            assert len(after_audit) == len(before_audit) + 1
            assert after_audit[: len(before_audit)] == before_audit
            migration_audit = (
                (
                    await connection.execute(
                        text(
                            "SELECT event, outcome, trace_id, occurred_at, actor_id, "
                            "session_id, target_id, status_code, error_code, "
                            "device_id, credential_id, key_id, assurance_level, reason "
                            "FROM auth_audit WHERE event = 'auth.migrated'"
                        )
                    )
                )
                .mappings()
                .one()
            )
            expected_reason = (
                f"migrated owner={owner_id} credentials=2 recovery=2 setup=0; "
                "discarded sessions=2 challenges=2 attempts=3"
            )
            assert migration_audit["outcome"] == "ok"
            assert migration_audit["trace_id"] == TRACE_ID
            assert migration_audit["occurred_at"] == NOW
            assert migration_audit["actor_id"] == owner_id
            assert migration_audit["session_id"] is None
            assert migration_audit["target_id"] == "auth_state"
            assert migration_audit["status_code"] == 200
            assert migration_audit["error_code"] is None
            assert migration_audit["device_id"] is None
            assert migration_audit["credential_id"] is None
            assert migration_audit["key_id"] is None
            assert migration_audit["assurance_level"] is None
            assert migration_audit["reason"] == expected_reason

            for marker in (
                setup_hash,
                session_one,
                session_two,
                challenge_one,
                challenge_two,
                valid_one["salt"],
                valid_one["digest"],
                valid_two["salt"],
                valid_two["digest"],
                str(active_entry["data"]),
            ):
                assert marker not in expected_reason

        # Re-running after a successful migration is a no-op with no duplicates.
        async with engine.begin() as connection:
            rerun = await connection.run_sync(
                lambda sync: migrate_auth_state_to_normalized(sync, now=NOW)
            )
        assert rerun.already_migrated is True
        assert rerun.credentials == 0
        assert rerun.recovery_codes == 0
        assert rerun.setup_tokens == 0
        assert rerun.audit_inserted is False

        async with engine.connect() as connection:
            assert (
                await connection.execute(
                    text("SELECT count(*) FROM passkey_credential")
                )
            ).scalar_one() == 2
            assert (
                await connection.execute(text("SELECT count(*) FROM recovery_code"))
            ).scalar_one() == 2
            assert (
                await connection.execute(text("SELECT count(*) FROM owner"))
            ).scalar_one() == 1
            assert len(await _audit_rows(connection)) == len(before_audit) + 1

        # A legacy row that reappears beside already matching target rows is
        # reconciled idempotently without duplicating data or audit entries.
        async with engine.begin() as connection:
            await connection.run_sync(lambda sync: auth_state.create(sync))
            await connection.execute(
                text(
                    "INSERT INTO auth_state (singleton, state) "
                    "VALUES (true, CAST(:state AS jsonb))"
                ),
                {"state": json.dumps(state)},
            )
        async with engine.begin() as connection:
            reconciled = await connection.run_sync(
                lambda sync: migrate_auth_state_to_normalized(sync, now=NOW)
            )
        assert reconciled.already_migrated is False
        assert reconciled.credentials == 2
        assert reconciled.recovery_codes == 2
        assert reconciled.audit_inserted is False

        async with engine.connect() as connection:
            tables = await connection.run_sync(
                lambda sync: set(inspect(sync).get_table_names())
            )
            assert "auth_state" not in tables
            assert (
                await connection.execute(
                    text("SELECT count(*) FROM passkey_credential")
                )
            ).scalar_one() == 2
            assert (
                await connection.execute(text("SELECT count(*) FROM recovery_code"))
            ).scalar_one() == 2
            assert (
                await connection.execute(text("SELECT count(*) FROM auth_audit"))
            ).scalar_one() == len(before_audit) + 1
    finally:
        await engine.dispose()


def test_setup_only_auth_state_migrates_setup_token(postgres_dsn: str) -> None:
    asyncio.run(_exercise_setup_only(postgres_dsn))


async def _exercise_setup_only(dsn: str) -> None:
    engine = create_engine(dsn)
    try:
        await _prepare_legacy_schema(engine)
        setup_hash = "e" * 64
        setup_expires = NOW.timestamp() + 900
        state: dict[str, object] = {
            "schema_version": 1,
            "owner_id": None,
            "pending_owner_id": str(uuid4()),
            "setup_hash": setup_hash,
            "setup_expires": setup_expires,
            "credentials": {},
            "sessions": {},
            "challenges": {},
            "recovery": [],
            "attempts": {},
        }
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE auth_state SET state = CAST(:state AS jsonb) "
                    "WHERE singleton = true"
                ),
                {"state": json.dumps(state)},
            )
        async with engine.begin() as connection:
            report = await connection.run_sync(
                lambda sync: migrate_auth_state_to_normalized(sync, now=NOW)
            )
        assert report.already_migrated is False
        assert report.owner_id is None
        assert report.credentials == 0
        assert report.recovery_codes == 0
        assert report.setup_tokens == 1
        assert report.discarded_sessions == 0
        assert report.discarded_challenges == 0
        assert report.discarded_attempts == 0

        async with engine.connect() as connection:
            assert (
                await connection.execute(text("SELECT count(*) FROM owner"))
            ).scalar_one() == 0
            row = (
                await connection.execute(
                    text("SELECT token_hash, expires_at, consumed_at FROM setup_token")
                )
            ).one()
            assert row.token_hash == setup_hash
            assert row.expires_at == datetime.fromtimestamp(setup_expires, tz=UTC)
            assert row.consumed_at is None
            audit = (
                await connection.execute(
                    text(
                        "SELECT actor_id, target_id, status_code, reason "
                        "FROM auth_audit WHERE event = 'auth.migrated'"
                    )
                )
            ).one()
            assert audit.actor_id is None
            assert audit.target_id == "auth_state"
            assert audit.status_code == 200
            assert audit.reason == (
                "migrated owner=none credentials=0 recovery=0 setup=1; "
                "discarded sessions=0 challenges=0 attempts=0"
            )
    finally:
        await engine.dispose()


def test_verification_mismatch_rolls_back_whole_transaction(postgres_dsn: str) -> None:
    asyncio.run(_exercise_verification_mismatch(postgres_dsn))


async def _exercise_verification_mismatch(dsn: str) -> None:
    engine = create_engine(dsn)
    try:
        await _prepare_legacy_schema(engine)
        owner_id = uuid4()
        key, entry, _ = _make_credential(
            label="Laptop Passkey", flags=0x1D, counter=7, revoked=False
        )
        state: dict[str, object] = {
            "schema_version": 1,
            "owner_id": str(owner_id),
            "pending_owner_id": str(uuid4()),
            "credentials": {key: entry},
            "sessions": {},
            "challenges": {},
            "recovery": [
                {
                    "salt": "55" * 16,
                    "digest": "pbkdf2_sha256$100000$" + "ee" * 32,
                    "expires": NOW.timestamp() + 3600,
                    "used": False,
                }
            ],
            "attempts": {},
        }
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE auth_state SET state = CAST(:state AS jsonb) "
                    "WHERE singleton = true"
                ),
                {"state": json.dumps(state)},
            )
            await _insert_existing_audit(connection, owner_id)

        async with engine.connect() as connection:
            before_state = (
                await connection.execute(text("SELECT state FROM auth_state"))
            ).scalar_one()
            before_audit = await _audit_rows(connection)

        def corrupt(sync_connection) -> None:
            sync_connection.execute(
                text("UPDATE passkey_credential SET sign_count = sign_count + 1")
            )

        async with engine.connect() as connection:
            with pytest.raises(AuthMigrationError):
                await connection.run_sync(
                    lambda sync: migrate_auth_state_to_normalized(
                        sync, now=NOW, _verify_hook=corrupt
                    )
                )
            await connection.rollback()

        await _assert_rollback_state(
            engine, before_state=before_state, before_audit=before_audit
        )
    finally:
        await engine.dispose()


def _bad_credential(mode: str) -> tuple[str, dict[str, object]]:
    credential_id = secrets.token_bytes(24)
    key = websafe_encode(credential_id)
    if mode == "id_mismatch":
        data = websafe_encode(
            bytes(
                AttestedCredentialData.create(
                    bytes(16),
                    credential_id,
                    ES256.from_cryptography_key(
                        ec.generate_private_key(ec.SECP256R1()).public_key()
                    ),
                )
            )
        )
        return key, {
            "id": websafe_encode(credential_id + b"x"),
            "data": data,
            "counter": 1,
            "flags": 1,
            "label": "Bad",
            "revoked": False,
        }
    if mode == "private_key":
        cose = cbor.encode(
            {
                1: 2,
                3: -7,
                -1: 1,
                -4: b"secret-private-key",
                -2: b"x" * 32,
                -3: b"y" * 32,
            }
        )
        raw = bytes(16) + len(credential_id).to_bytes(2, "big") + credential_id + cose
        return key, {
            "id": key,
            "data": websafe_encode(raw),
            "counter": 1,
            "flags": 1,
            "label": "Bad",
            "revoked": False,
        }
    raise AssertionError(mode)


@pytest.mark.parametrize("mode", ["id_mismatch", "private_key"])
def test_malformed_or_private_key_credential_rolls_back(
    postgres_dsn: str, mode: str
) -> None:
    asyncio.run(_exercise_bad_credential(postgres_dsn, mode))


async def _exercise_bad_credential(dsn: str, mode: str) -> None:
    engine = create_engine(dsn)
    try:
        await _prepare_legacy_schema(engine)
        owner_id = uuid4()
        key, entry = _bad_credential(mode)
        state: dict[str, object] = {
            "schema_version": 1,
            "owner_id": str(owner_id),
            "pending_owner_id": str(uuid4()),
            "credentials": {key: entry},
            "sessions": {},
            "challenges": {},
            "recovery": [],
            "attempts": {},
        }
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE auth_state SET state = CAST(:state AS jsonb) "
                    "WHERE singleton = true"
                ),
                {"state": json.dumps(state)},
            )
            await _insert_existing_audit(connection, owner_id)

        async with engine.connect() as connection:
            before_state = (
                await connection.execute(text("SELECT state FROM auth_state"))
            ).scalar_one()
            before_audit = await _audit_rows(connection)

        async with engine.connect() as connection:
            with pytest.raises(AuthMigrationError):
                await connection.run_sync(
                    lambda sync: migrate_auth_state_to_normalized(sync, now=NOW)
                )
            await connection.rollback()

        await _assert_rollback_state(
            engine, before_state=before_state, before_audit=before_audit
        )
    finally:
        await engine.dispose()


def test_alembic_0047_migrates_and_drops_auth_state(postgres_dsn: str) -> None:
    asyncio.run(_exercise_alembic_0047_upgrade(postgres_dsn))


async def _exercise_alembic_0047_upgrade(dsn: str) -> None:
    engine = create_engine(dsn)
    try:
        await _prepare_legacy_schema(engine)
        now = datetime.now(UTC)
        owner_id = uuid4()
        key, entry, expected = _make_credential(
            label="Laptop Passkey", flags=0x1D, counter=4, revoked=False
        )
        session_one = "0123456789abcdef" * 4
        challenge_one = "1122334455667788" * 4
        recovery = {
            "salt": "0011223344556677" * 2,
            "digest": "pbkdf2_sha256$100000$" + "a1b2c3d4e5f60718" * 4,
            "expires": now.timestamp() + 3600,
            "used": False,
        }
        state: dict[str, object] = {
            "schema_version": 1,
            "owner_id": str(owner_id),
            "pending_owner_id": str(uuid4()),
            "credentials": {key: entry},
            "sessions": {
                session_one: {
                    "id": str(uuid4()),
                    "secret_hash": session_one,
                    "csrf_hash": "abcdef0123456789" * 4,
                    "credential_id": key,
                    "issued": now.timestamp() - 100,
                    "seen": now.timestamp() - 10,
                    "expires": now.timestamp() + 3600,
                    "verified": now.timestamp() - 100,
                    "revoked": False,
                    "recovery": False,
                }
            },
            "challenges": {
                challenge_one: {
                    "purpose": "login",
                    "state": {"challenge": "synthetic"},
                    "expires": now.timestamp() + 120,
                    "binding": session_one,
                }
            },
            "recovery": [recovery],
            "attempts": {"auth": [now.timestamp() - 5]},
        }
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE auth_state SET state = CAST(:state AS jsonb) "
                    "WHERE singleton = true"
                ),
                {"state": json.dumps(state)},
            )
            await _insert_existing_audit(connection, owner_id)

        async with engine.connect() as connection:
            await connection.run_sync(lambda sync: _upgrade_to(sync, "head"))
            await connection.commit()

        async with engine.connect() as connection:
            tables = await connection.run_sync(
                lambda sync: set(inspect(sync).get_table_names())
            )
            assert "auth_state" not in tables
            revision = (
                await connection.execute(
                    text("SELECT version_num FROM alembic_version")
                )
            ).scalar_one()
            assert revision == head_revision()
            owner_row = (
                await connection.execute(
                    text("SELECT id FROM owner WHERE singleton = true")
                )
            ).one()
            assert owner_row.id == owner_id
            credential_row = (
                (
                    await connection.execute(
                        text(
                            "SELECT credential_id, label, sign_count, flags "
                            "FROM passkey_credential"
                        )
                    )
                )
                .mappings()
                .one()
            )
            assert credential_row["credential_id"] == key
            assert credential_row["label"] == "Laptop Passkey"
            assert credential_row["sign_count"] == 4
            assert credential_row["flags"] == 0x1D
            assert (
                await connection.execute(text("SELECT count(*) FROM recovery_code"))
            ).scalar_one() == 1
            audit = (
                (
                    await connection.execute(
                        text(
                            "SELECT event, outcome, actor_id, target_id, reason "
                            "FROM auth_audit WHERE event = 'auth.migrated'"
                        )
                    )
                )
                .mappings()
                .one()
            )
            assert audit["outcome"] == "ok"
            assert audit["actor_id"] == owner_id
            assert audit["target_id"] == "auth_state"
            assert "credentials=1 recovery=1 setup=0" in audit["reason"]
            assert "discarded sessions=1 challenges=1 attempts=1" in audit["reason"]

        store = PostgresNormalizedAuthStore(create_sessionmaker(engine))
        async with store.transaction() as tx:
            owner = await tx.devices.get_owner()
            assert owner is not None
            assert owner.id == owner_id
            credentials = await tx.credentials.list_credentials(owner_id)
            assert [item.credential_id for item in credentials] == [key]
            assert bytes(credentials[0].public_key) == expected["public_key"]
            recovery_codes = await tx.credentials.list_active_recovery_codes(
                owner_id, now=now
            )
            assert len(recovery_codes) == 1
            assert recovery_codes[0].salt == recovery["salt"]
            assert recovery_codes[0].digest == recovery["digest"]
    finally:
        await engine.dispose()


def test_alembic_0047_downgrade_requires_backup_restore(postgres_dsn: str) -> None:
    asyncio.run(_exercise_alembic_0047_downgrade(postgres_dsn))


async def _exercise_alembic_0047_downgrade(dsn: str) -> None:
    await apply_migrations(dsn)
    engine = create_engine(dsn)
    try:
        async with engine.connect() as connection:
            with pytest.raises(
                RuntimeError, match="pre-migration PostgreSQL backup"
            ):
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, PRE_MIGRATION_REVISION)
                )
            await connection.rollback()
        async with engine.connect() as connection:
            revision = (
                await connection.execute(
                    text("SELECT version_num FROM alembic_version")
                )
            ).scalar_one()
            tables = await connection.run_sync(
                lambda sync: set(inspect(sync).get_table_names())
            )
        assert revision == head_revision()
        assert "auth_state" not in tables
        assert "passkey_credential" in tables
    finally:
        await engine.dispose()


def test_runtime_code_does_not_reference_auth_state() -> None:
    root = Path(__file__).resolve().parents[1]
    allowed = (
        root
        / "packages"
        / "persistence"
        / "src"
        / "pda_persistence"
        / "auth_migration.py"
    ).resolve()
    pattern = re.compile(r"(?<![A-Za-z0-9_])auth_state(?![A-Za-z0-9_])")
    suffixes = {
        ".py",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".json",
        ".sql",
        ".toml",
        ".yaml",
        ".yml",
        ".html",
        ".css",
    }
    skipped_directories = {"node_modules", "__pycache__", "dist", "build", ".venv"}
    hits: list[str] = []
    for base_name in ("apps", "packages"):
        for path in (root / base_name).rglob("*"):
            if not path.is_file() or path.suffix not in suffixes:
                continue
            if any(part in skipped_directories for part in path.parts):
                continue
            if path.resolve() == allowed:
                continue
            content = path.read_text(encoding="utf-8", errors="ignore")
            if pattern.search(content):
                hits.append(str(path.relative_to(root)))
    assert hits == []


def test_internal_owner_principal_store_operation_needs_no_browser_session() -> None:
    asyncio.run(_exercise_internal_owner_principal())


async def _exercise_internal_owner_principal() -> None:
    owner_id = uuid4()
    invocations: list[str] = []

    async def invoke(arguments: ToolArguments, trace: Trace) -> dict[str, JsonValue]:
        del arguments, trace
        invocations.append("invoked")
        return {"ok": True}

    tool = RegisteredTool(
        ToolDefinition(
            tool_id="internal.owner",
            effect=Effect.TASK_READ,
            argument_type=ToolArguments,
            roles=frozenset({"scheduler"}),
            resources=frozenset({"tasks"}),
        ),
        invoke,
    )
    store = MemoryToolStore()
    service = ToolService(store, ToolRegistry([tool]))
    principal = Principal(
        owner_id=owner_id,
        session_id=None,
        mode="enforce",
        authenticated=True,
        role="scheduler",
        source="agent",
    )

    async def reader(*, revalidate: bool = False) -> Principal:
        del revalidate
        return principal

    trace = Trace(correlation_id=uuid4(), request_id=uuid4(), job_id=uuid4())
    call = await service.prepare(
        reader, trace, "internal.owner", {"resource_id": "tasks"}, uuid4()
    )
    receipt = await service.execute(
        reader, call.id, "internal.owner", {"resource_id": "tasks"}
    )
    assert receipt.status == "succeeded"
    assert receipt.result == {"ok": True}
    assert invocations == ["invoked"]
    stored = store.calls[call.id]
    assert stored.principal == principal
    assert stored.principal.session_id is None
    audit = store.audit[-1]
    assert audit.event == "succeeded"
    assert audit.actor_id == owner_id
    assert audit.session_id is None
    assert audit.role == "scheduler"
    assert audit.source == "agent"
