"""Normalized authentication schema and Alembic migration tests (issue #462)."""

import asyncio
import json
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from pda_persistence.alembic_runner import apply_migrations, migration_config
from pda_persistence.db import create_engine
from pda_persistence.schema import metadata

NEW_AUTH_TABLES = {
    "passkey_credential",
    "device",
    "device_key",
    "auth_session",
    "session_token",
    "auth_challenge",
    "recovery_code",
    "setup_token",
    "auth_attempt",
    "auth_revocation",
    "auth_meta",
}
ADDED_COLUMNS = {
    "owner": {"display_name", "updated_at"},
    "auth_audit": {
        "device_id",
        "credential_id",
        "key_id",
        "assurance_level",
        "reason",
    },
}
FORBIDDEN_SECRET_SUBSTRINGS = ("token", "secret", "private_key", "challenge", "code")
PREVIOUS_REVISION = "a7d4c2e9f1b6"


def _upgrade_to(sync_connection, revision: str) -> None:
    cfg = migration_config()
    cfg.attributes["connection"] = sync_connection
    command.upgrade(cfg, revision)


def _downgrade_to(sync_connection, revision: str) -> None:
    cfg = migration_config()
    cfg.attributes["connection"] = sync_connection
    command.downgrade(cfg, revision)


def test_schema_metadata_declares_normalized_auth_tables() -> None:
    assert "auth_identity" not in metadata.tables
    assert "auth_state" not in metadata.tables
    assert NEW_AUTH_TABLES <= set(metadata.tables)
    assert {"display_name", "updated_at"} <= set(metadata.tables["owner"].c.keys())
    assert {
        "device_id",
        "credential_id",
        "key_id",
        "assurance_level",
        "reason",
    } <= set(metadata.tables["auth_audit"].c.keys())


def test_auth_schema_columns_are_timezone_aware_and_avoid_plaintext_secrets(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                rows = (
                    await connection.execute(
                        text(
                            "SELECT table_name, column_name, data_type "
                            "FROM information_schema.columns "
                            "WHERE table_schema = 'public' "
                            "ORDER BY table_name, ordinal_position"
                        )
                    )
                ).all()
        finally:
            await engine.dispose()

        checked: dict[str, set[str]] = {}
        timestamp_columns: list[str] = []
        for row in rows:
            if row.table_name in NEW_AUTH_TABLES:
                pass
            elif row.table_name in ADDED_COLUMNS:
                if row.column_name not in ADDED_COLUMNS[row.table_name]:
                    continue
            else:
                continue
            checked.setdefault(row.table_name, set()).add(row.column_name)
            if row.column_name.endswith("_at") or row.data_type.startswith("timestamp"):
                timestamp_columns.append(f"{row.table_name}.{row.column_name}")
                assert row.data_type == "timestamp with time zone", (
                    f"{row.table_name}.{row.column_name} must be "
                    f"timestamp with time zone, got {row.data_type}"
                )
            lowered = row.column_name.lower()
            if any(pattern in lowered for pattern in FORBIDDEN_SECRET_SUBSTRINGS):
                assert (
                    lowered.endswith("_hash")
                    or lowered in {"salt", "digest"}
                    or lowered.startswith("public_key")
                ), f"{row.table_name}.{row.column_name} may store plaintext secret data"

        assert NEW_AUTH_TABLES <= set(checked)
        assert ADDED_COLUMNS["owner"] <= checked["owner"]
        assert ADDED_COLUMNS["auth_audit"] <= checked["auth_audit"]
        assert timestamp_columns

    asyncio.run(exercise())


def test_auth_schema_migration_creates_tables_constraints_and_seed(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                tables = await connection.run_sync(
                    lambda sync: set(inspect(sync).get_table_names())
                )
                indexes = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT indexname FROM pg_indexes "
                                "WHERE schemaname = 'public'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                meta = (
                    await connection.execute(
                        text(
                            "SELECT singleton, schema_version, "
                            "revocation_high_water, restore_guard_at FROM auth_meta"
                        )
                    )
                ).one()
                privileges = (
                    await connection.execute(
                        text(
                            "SELECT "
                            "has_table_privilege('public', 'auth_revocation', "
                            "'UPDATE') AS can_update, "
                            "has_table_privilege('public', 'auth_revocation', "
                            "'DELETE') AS can_delete, "
                            "has_table_privilege('public', 'auth_revocation', "
                            "'TRUNCATE') AS can_truncate"
                        )
                    )
                ).one()
            assert NEW_AUTH_TABLES <= tables
            assert "auth_identity" not in tables
            assert meta.singleton is True
            assert meta.schema_version == 1
            assert meta.revocation_high_water == 0
            assert meta.restore_guard_at is None
            assert privileges.can_update is False
            assert privileges.can_delete is False
            assert privileges.can_truncate is False
            assert {
                "passkey_credential_owner",
                "passkey_credential_owner_active",
                "device_owner",
                "device_owner_trust_state",
                "device_key_device",
                "device_key_device_active",
                "auth_session_owner_issued",
                "auth_session_device",
                "auth_session_initial_credential",
                "auth_session_active_expiry",
                "session_token_session",
                "session_token_current_unique",
                "auth_challenge_expires_at",
                "auth_challenge_session",
                "auth_challenge_device",
                "recovery_code_owner_generation",
                "recovery_code_active",
                "setup_token_expires_at",
                "auth_attempt_bucket_time",
                "auth_attempt_occurred_at",
                "auth_revocation_entity",
                "auth_revocation_revoked_at",
            } <= indexes

            async with engine.begin() as connection:
                owner_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO owner (id) VALUES (gen_random_uuid()) "
                            "RETURNING id"
                        )
                    )
                ).scalar_one()

                async def reject(sql: str, params: dict[str, object]) -> None:
                    savepoint = await connection.begin_nested()
                    try:
                        with pytest.raises(IntegrityError):
                            await connection.execute(text(sql), params)
                    finally:
                        await savepoint.rollback()

                credential_id = uuid4()
                await connection.execute(
                    text(
                        "INSERT INTO passkey_credential "
                        "(id, owner_id, credential_id, public_key) "
                        "VALUES (:id, :owner, 'cred-1', :public_key)"
                    ),
                    {"id": credential_id, "owner": owner_id, "public_key": b"pk"},
                )
                defaults = (
                    await connection.execute(
                        text(
                            "SELECT transports, sign_count, flags, label "
                            "FROM passkey_credential WHERE id = :id"
                        ),
                        {"id": credential_id},
                    )
                ).one()
                assert defaults.transports == []
                assert defaults.sign_count == 0
                assert defaults.flags == 0
                assert defaults.label == "Passkey"
                await reject(
                    "INSERT INTO passkey_credential "
                    "(id, owner_id, credential_id, public_key, sign_count) "
                    "VALUES (gen_random_uuid(), :owner, 'cred-2', :pk, -1)",
                    {"owner": owner_id, "pk": b"pk"},
                )
                await reject(
                    "INSERT INTO passkey_credential "
                    "(id, owner_id, credential_id, public_key, label) "
                    "VALUES (gen_random_uuid(), :owner, 'cred-3', :pk, '')",
                    {"owner": owner_id, "pk": b"pk"},
                )
                await reject(
                    "INSERT INTO passkey_credential "
                    "(id, owner_id, credential_id, public_key, revoked_reason) "
                    "VALUES (gen_random_uuid(), :owner, 'cred-4', :pk, 'lost')",
                    {"owner": owner_id, "pk": b"pk"},
                )
                await reject(
                    "INSERT INTO passkey_credential "
                    "(id, owner_id, credential_id, public_key) "
                    "VALUES (gen_random_uuid(), :owner, 'cred-1', :pk)",
                    {"owner": owner_id, "pk": b"pk"},
                )

                device_id = uuid4()
                await connection.execute(
                    text(
                        "INSERT INTO device (id, owner_id, name, client_type) "
                        "VALUES (:id, :owner, 'Browser', 'browser')"
                    ),
                    {"id": device_id, "owner": owner_id},
                )
                device_defaults = (
                    await connection.execute(
                        text(
                            "SELECT assurance_level, trust_state, version, "
                            "capabilities FROM device WHERE id = :id"
                        ),
                        {"id": device_id},
                    )
                ).one()
                assert device_defaults.assurance_level == 0
                assert device_defaults.trust_state == "pending"
                assert device_defaults.version == 1
                assert device_defaults.capabilities == {}
                await reject(
                    "INSERT INTO device "
                    "(id, owner_id, name, client_type, assurance_level) "
                    "VALUES (gen_random_uuid(), :owner, 'Bad', 'browser', 3)",
                    {"owner": owner_id},
                )
                await reject(
                    "INSERT INTO device "
                    "(id, owner_id, name, client_type, revoked_at) "
                    "VALUES (gen_random_uuid(), :owner, 'Bad', 'browser', now())",
                    {"owner": owner_id},
                )
                await reject(
                    "INSERT INTO device "
                    "(id, owner_id, name, client_type, trust_state) "
                    "VALUES (gen_random_uuid(), :owner, 'Bad', 'browser', 'revoked')",
                    {"owner": owner_id},
                )
                await reject(
                    "INSERT INTO device "
                    "(id, owner_id, name, client_type, trust_established_at, "
                    "trust_expires_at) VALUES (gen_random_uuid(), :owner, 'Bad', "
                    "'browser', now(), now() - interval '1 second')",
                    {"owner": owner_id},
                )

                key_id = uuid4()
                await connection.execute(
                    text(
                        "INSERT INTO device_key "
                        "(id, device_id, key_id, public_key_jwk) "
                        "VALUES (:id, :device, 'key-1', '{}'::jsonb)"
                    ),
                    {"id": key_id, "device": device_id},
                )
                key_defaults = (
                    await connection.execute(
                        text(
                            "SELECT algorithm, protection FROM device_key "
                            "WHERE id = :id"
                        ),
                        {"id": key_id},
                    )
                ).one()
                assert key_defaults.algorithm == "ES256"
                assert key_defaults.protection == "unknown"
                await reject(
                    "INSERT INTO device_key "
                    "(id, device_id, key_id, public_key_jwk, rotated_from_key_id) "
                    "VALUES (gen_random_uuid(), :device, 'key-2', '{}'::jsonb, "
                    "gen_random_uuid())",
                    {"device": device_id},
                )
                await reject(
                    "INSERT INTO device_key "
                    "(id, device_id, key_id, public_key_jwk, protection) "
                    "VALUES (gen_random_uuid(), :device, 'key-3', '{}'::jsonb, "
                    "'invalid')",
                    {"device": device_id},
                )
                await reject(
                    "INSERT INTO device_key "
                    "(id, device_id, key_id, public_key_jwk) "
                    "VALUES (gen_random_uuid(), :device, 'key-1', '{}'::jsonb)",
                    {"device": device_id},
                )

                session_id = uuid4()
                await connection.execute(
                    text(
                        "INSERT INTO auth_session "
                        "(id, owner_id, device_id, auth_method, binding_level, "
                        "absolute_expires_at) "
                        "VALUES (:id, :owner, :device, 'passkey', 1, "
                        "now() + interval '1 hour')"
                    ),
                    {"id": session_id, "owner": owner_id, "device": device_id},
                )
                await reject(
                    "INSERT INTO auth_session "
                    "(id, owner_id, auth_method, binding_level, "
                    "absolute_expires_at) "
                    "VALUES (gen_random_uuid(), :owner, 'passkey', 1, "
                    "now() + interval '1 hour')",
                    {"owner": owner_id},
                )
                await reject(
                    "INSERT INTO auth_session "
                    "(id, owner_id, device_id, auth_method, binding_level, "
                    "recovery, absolute_expires_at) "
                    "VALUES (gen_random_uuid(), :owner, :device, 'recovery', 1, "
                    "true, now() + interval '1 hour')",
                    {"owner": owner_id, "device": device_id},
                )
                await reject(
                    "INSERT INTO auth_session "
                    "(id, owner_id, auth_method, issued_at, absolute_expires_at) "
                    "VALUES (gen_random_uuid(), :owner, 'passkey', now(), now())",
                    {"owner": owner_id},
                )
                await reject(
                    "INSERT INTO auth_session "
                    "(id, owner_id, auth_method, absolute_expires_at) "
                    "VALUES (gen_random_uuid(), :owner, 'magic', "
                    "now() + interval '1 hour')",
                    {"owner": owner_id},
                )

                await connection.execute(
                    text(
                        "INSERT INTO session_token "
                        "(id, session_id, token_hash, csrf_hash) "
                        "VALUES (gen_random_uuid(), :session, 'token-1', 'csrf-1')"
                    ),
                    {"session": session_id},
                )
                await reject(
                    "INSERT INTO session_token "
                    "(id, session_id, token_hash, csrf_hash) "
                    "VALUES (gen_random_uuid(), :session, 'token-2', 'csrf-2')",
                    {"session": session_id},
                )
                await reject(
                    "INSERT INTO session_token "
                    "(id, session_id, token_hash, csrf_hash, grace_expires_at) "
                    "VALUES (gen_random_uuid(), :session, 'token-3', 'csrf-3', "
                    "now() + interval '1 minute')",
                    {"session": session_id},
                )
                await reject(
                    "INSERT INTO session_token "
                    "(id, session_id, token_hash, csrf_hash, retired_at, "
                    "grace_expires_at) VALUES (gen_random_uuid(), :session, "
                    "'token-4', 'csrf-4', now(), now())",
                    {"session": session_id},
                )
                second_session_id = uuid4()
                await connection.execute(
                    text(
                        "INSERT INTO auth_session "
                        "(id, owner_id, device_id, auth_method, binding_level, "
                        "absolute_expires_at) "
                        "VALUES (:id, :owner, :device, 'passkey', 1, "
                        "now() + interval '1 hour')"
                    ),
                    {
                        "id": second_session_id,
                        "owner": owner_id,
                        "device": device_id,
                    },
                )
                await reject(
                    "INSERT INTO session_token "
                    "(id, session_id, token_hash, csrf_hash) "
                    "VALUES (gen_random_uuid(), :session, 'token-1', 'csrf-5')",
                    {"session": second_session_id},
                )

                await connection.execute(
                    text(
                        "INSERT INTO auth_challenge "
                        "(id, purpose, challenge_hash, binding_type, binding_id, "
                        "expires_at) VALUES (gen_random_uuid(), 'login', 'ch-1', "
                        "'session', 'binding', now() + interval '2 minutes')"
                    )
                )
                await reject(
                    "INSERT INTO auth_challenge "
                    "(id, purpose, challenge_hash, binding_type, binding_id, "
                    "expires_at) VALUES (gen_random_uuid(), 'unknown', 'ch-2', "
                    "'session', 'binding', now() + interval '2 minutes')",
                    {},
                )
                await reject(
                    "INSERT INTO auth_challenge "
                    "(id, purpose, challenge_hash, binding_type, binding_id, "
                    "created_at, expires_at) VALUES (gen_random_uuid(), 'login', "
                    "'ch-3', 'session', 'binding', now(), now())",
                    {},
                )

                await connection.execute(
                    text(
                        "INSERT INTO recovery_code "
                        "(id, owner_id, salt, digest, expires_at) "
                        "VALUES (gen_random_uuid(), :owner, 'salt', 'digest', "
                        "now() + interval '1 day')"
                    ),
                    {"owner": owner_id},
                )
                await reject(
                    "INSERT INTO recovery_code "
                    "(id, owner_id, salt, digest, expires_at, used_at, revoked_at) "
                    "VALUES (gen_random_uuid(), :owner, 'salt', 'digest', "
                    "now() + interval '1 day', now(), now())",
                    {"owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO setup_token (token_hash, expires_at) "
                        "VALUES ('setup-1', now() + interval '10 minutes')"
                    )
                )
                await connection.execute(
                    text("INSERT INTO auth_attempt (bucket_hash) VALUES ('bucket')")
                )
                await connection.execute(
                    text(
                        "INSERT INTO auth_revocation "
                        "(entity_type, entity_id, reason, actor, trace_id) "
                        "VALUES ('device', :entity, 'lost', 'owner', :trace)"
                    ),
                    {"entity": device_id, "trace": uuid4()},
                )
                await reject(
                    "INSERT INTO auth_revocation "
                    "(entity_type, entity_id, reason, actor, trace_id) "
                    "VALUES ('unknown', :entity, 'lost', 'owner', :trace)",
                    {"entity": device_id, "trace": uuid4()},
                )
                await reject(
                    "INSERT INTO auth_revocation "
                    "(entity_type, entity_id, reason, actor, trace_id) "
                    "VALUES ('device', :entity, '', 'owner', :trace)",
                    {"entity": device_id, "trace": uuid4()},
                )
                await reject(
                    "INSERT INTO auth_audit "
                    "(event, outcome, trace_id, occurred_at, assurance_level) "
                    "VALUES ('test', 'ok', :trace, now(), 3)",
                    {"trace": uuid4()},
                )
                await reject(
                    "UPDATE auth_meta SET schema_version = 0",
                    {},
                )
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_auth_schema_migration_downgrade_preserves_existing_data(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        trace_id = uuid4()
        synthetic_state = {"schema_version": 1, "owner_id": str(owner_id)}
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, PREVIOUS_REVISION)
                )
                await connection.commit()
            async with engine.begin() as connection:
                await connection.execute(
                    text("UPDATE auth_state SET state = CAST(:state AS jsonb)"),
                    {"state": json.dumps(synthetic_state)},
                )
                audit_row = (
                    await connection.execute(
                        text(
                            "INSERT INTO auth_audit "
                            "(event, outcome, trace_id, occurred_at) "
                            "VALUES ('login', 'ok', :trace, now()) "
                            "RETURNING id, occurred_at"
                        ),
                        {"trace": trace_id},
                    )
                ).one()
            audit_id = audit_row.id
            audit_occurred_at = audit_row.occurred_at

            async def assert_preserved(connection) -> None:
                state = (
                    await connection.execute(text("SELECT state FROM auth_state"))
                ).scalar_one()
                audit = (
                    await connection.execute(
                        text(
                            "SELECT id, event, outcome, trace_id, occurred_at "
                            "FROM auth_audit WHERE id = :id"
                        ),
                        {"id": audit_id},
                    )
                ).one()
                assert state == synthetic_state
                assert audit.id == audit_id
                assert audit.event == "login"
                assert audit.outcome == "ok"
                assert audit.trace_id == trace_id
                assert audit.occurred_at == audit_occurred_at

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "c4a9e2f7b1d6")
                )
                await connection.commit()
            async with engine.begin() as connection:
                await assert_preserved(connection)
                await connection.execute(
                    text(
                        "INSERT INTO owner (id, display_name, updated_at) "
                        "VALUES (:id, 'Synthetic Owner', now())"
                    ),
                    {"id": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO passkey_credential "
                        "(id, owner_id, credential_id, public_key) "
                        "VALUES (gen_random_uuid(), :owner, 'cred-1', :pk)"
                    ),
                    {"owner": owner_id, "pk": b"pk"},
                )
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, PREVIOUS_REVISION)
                )
                await connection.commit()
            async with engine.connect() as connection:
                tables = await connection.run_sync(
                    lambda sync: set(inspect(sync).get_table_names())
                )
                owner_columns = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'owner'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                audit_columns = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'auth_audit'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                constraints = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT conname FROM pg_constraint "
                                "WHERE conrelid = 'auth_audit'::regclass"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                await assert_preserved(connection)
                owner = (
                    await connection.execute(
                        text("SELECT id, event_sequence FROM owner WHERE id = :id"),
                        {"id": owner_id},
                    )
                ).one()
            assert not NEW_AUTH_TABLES & tables
            assert "auth_state" in tables
            assert {"display_name", "updated_at"}.isdisjoint(owner_columns)
            assert {
                "device_id",
                "credential_id",
                "key_id",
                "assurance_level",
                "reason",
            }.isdisjoint(audit_columns)
            assert "auth_audit_assurance_level_check" not in constraints
            assert owner.id == owner_id
            assert owner.event_sequence == 0

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "c4a9e2f7b1d6")
                )
                await connection.commit()
            async with engine.connect() as connection:
                restored_tables = await connection.run_sync(
                    lambda sync: set(inspect(sync).get_table_names())
                )
                restored_meta = (
                    await connection.execute(
                        text(
                            "SELECT schema_version, revocation_high_water "
                            "FROM auth_meta"
                        )
                    )
                ).one()
                await assert_preserved(connection)
            assert NEW_AUTH_TABLES <= restored_tables
            assert restored_meta.schema_version == 1
            assert restored_meta.revocation_high_water == 0
        finally:
            await engine.dispose()

    asyncio.run(exercise())
