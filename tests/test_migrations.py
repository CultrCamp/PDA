"""Alembic migration baseline tests (ADR-023)."""

import asyncio
import hashlib
import json
from secrets import token_bytes
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from alembic.util import CommandError
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from pda_mcp.model import Effect, IntegrationTool, WidgetMode
from pda_memory import normalize_content
from pda_persistence.alembic_runner import (
    MigrationError,
    _is_ignorable_migration_error,
    apply_migrations,
    current_revision,
    head_revision,
    migration_config,
    migration_directory,
    require_head,
)
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.integrations import PostgresIntegrationStore
from pda_persistence.memory import memory_aad
from pda_persistence.parts import WidgetPart
from pda_persistence.postgres import PostgresChat
from pda_persistence.schema import metadata
from pda_persistence.settings import ChatCipher

EXPECTED_ORDER = [
    "0001_base.sql",
    "0002_providers.sql",
    "0003_characters.sql",
    "0004_chat.sql",
    "0005_worker_heartbeat.sql",
    "0006_auth.sql",
    "0007_tool_policy.sql",
    "0008_emotion.sql",
    "0009_provider_adapter_typecast.sql",
    "0010_character_voice_options.sql",
    "0011_chat_voice.sql",
    "0012_character_model_id_format.sql",
    "0013_memory.sql",
    "0014_personality_history.sql",
    "0015_tool_policy_immediate.sql",
    "0016_retention_ephemeral.sql",
    "0017_knowledge_hybrid_search.sql",
    "0018_notifications.sql",
    "0019_mail_accounts.sql",
    "0020_mcp_integrations.sql",
    "0021_chat_parts_widgets.sql",
    "0022_provider_decision_types.sql",
    "0023_integration_tool_effect.sql",
    "0024_integration_auth_and_cwd.sql",
    "0025_integration_oauth2_flow.sql",
    "0026_character_speech_profile.sql",
    "0027_chat_attachments.sql",
    "0028_tool_policy_legacy_checks.sql",
    "0029_jobs_and_agent_runs.sql",
    "0030_realtime_event_stream.sql",
    "0031_context_capture.sql",
    "0032_active_character.sql",
    "0033_notification_channels.sql",
    "0034_context_capture_tombstone.sql",
    "0035_context_capture_limits.sql",
    "0036_chat_submission_receipt.sql",
    "0037_chat_submission_tombstone.sql",
    "0038_drop_widget_placement.sql",
    "0039_chat_outbox_stream_seq.sql",
    "0040_memory_encryption.sql",
    "0041_integration_tool_effect_default.sql",
    "0042_chat_submission_backfill.sql",
    "0043_mcp_tool_schema_widget_match.sql",
    "0044_mcp_prompts_resources.sql",
    "0045_normalized_auth_schema.sql",
    "0046_auth_proof_jti.sql",
    "0047_migrate_auth_state.sql",
    "0048_notification_audit_append_only.sql",
    "0049_attachment_file_storage.sql",
    "0050_character_voice_style_description.sql",
]

# Revision 0047 irreversibly drops auth_state, so round-trip migration tests
# downgrade no further than the last reversible revision (0046).
REVERSIBLE_HEAD = "9f3b7c2e5a81"


def _revision_chain() -> list[str]:
    script = ScriptDirectory.from_config(migration_config())
    heads = script.get_heads()
    assert len(heads) == 1
    chain: list[str] = []
    current: str | None = heads[0]
    while current is not None:
        revision = script.get_revision(current)
        assert revision is not None
        chain.append(revision.revision)
        down = revision.down_revision
        if isinstance(down, (list, tuple)):
            down = down[0] if down else None
        current = down
    chain.reverse()
    return chain


def test_migration_chain_has_single_head_and_expected_order() -> None:
    chain = _revision_chain()
    assert len(chain) == len(EXPECTED_ORDER)
    assert head_revision() == chain[-1]
    script = ScriptDirectory.from_config(migration_config())
    doc = {rev.revision: rev.doc for rev in script.walk_revisions()}
    # Each converted revision docstring records the original SQL file name.
    recorded = [doc[revision] for revision in chain]
    for name, docstring in zip(EXPECTED_ORDER, recorded, strict=True):
        assert name in (docstring or ""), (name, docstring)


def test_drop_widget_placement_migration_uses_fresh_revision_id() -> None:
    script = ScriptDirectory.from_config(migration_config())
    revision = script.get_revision("c7a9e2d4f6b1")
    assert revision is not None
    assert revision.revision != "f1b6d3e9c4a2"
    assert revision.down_revision == "b8e4f1a6c2d9"
    assert "0038_drop_widget_placement.sql" in (revision.doc or "")
    assert "c7a9e2d4f6b1" in _revision_chain()
    with pytest.raises(CommandError):
        script.get_revision("f1b6d3e9c4a2")


def test_chat_outbox_stream_seq_migration_creates_and_drops_index(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "c7a9e2d4f6b1")
                )
                await connection.commit()
            async with engine.connect() as connection:
                before = (
                    await connection.execute(
                        text(
                            "SELECT indexname FROM pg_indexes "
                            "WHERE schemaname = 'public' "
                            "AND tablename = 'chat_outbox' "
                            "AND indexname = 'chat_outbox_stream_seq'"
                        )
                    )
                ).scalar_one_or_none()
                assert before is None

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, REVERSIBLE_HEAD)
                )
                await connection.commit()
            async with engine.connect() as connection:
                definition = (
                    await connection.execute(
                        text(
                            "SELECT indexdef FROM pg_indexes "
                            "WHERE schemaname = 'public' "
                            "AND tablename = 'chat_outbox' "
                            "AND indexname = 'chat_outbox_stream_seq'"
                        )
                    )
                ).scalar_one()
                assert "(stream_id, seq)" in definition

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "c7a9e2d4f6b1")
                )
                await connection.commit()
            async with engine.connect() as connection:
                after = (
                    await connection.execute(
                        text(
                            "SELECT indexname FROM pg_indexes "
                            "WHERE schemaname = 'public' "
                            "AND tablename = 'chat_outbox' "
                            "AND indexname = 'chat_outbox_stream_seq'"
                        )
                    )
                ).scalar_one_or_none()
                assert after is None
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_apply_migrations_from_empty_reaches_head_and_is_idempotent(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        assert await current_revision(postgres_dsn) is None
        first = await apply_migrations(postgres_dsn)
        assert first == [head_revision()]
        assert await current_revision(postgres_dsn) == head_revision()
        assert await apply_migrations(postgres_dsn) == []
        await require_head(postgres_dsn)

    asyncio.run(exercise())


def test_migrations_use_alembic_version_only(postgres_dsn: str) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                tables = await connection.run_sync(
                    lambda sync: set(inspect(sync).get_table_names())
                )
        finally:
            await engine.dispose()
        assert "alembic_version" in tables
        assert "schema_version" not in tables

    asyncio.run(exercise())


def test_full_schema_contains_tables_views_extensions_and_partitions(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine: AsyncEngine = create_engine(postgres_dsn)
        sessions: async_sessionmaker[AsyncSession] = create_sessionmaker(engine)
        try:
            async with sessions() as session:
                tables = set(
                    (
                        await session.execute(
                            text(
                                "SELECT tablename FROM pg_tables "
                                "WHERE schemaname = 'public'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                views = set(
                    (
                        await session.execute(
                            text(
                                "SELECT table_name FROM information_schema.views "
                                "WHERE table_schema = 'public'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                extensions = set(
                    (await session.execute(text("SELECT extname FROM pg_extension")))
                    .scalars()
                    .all()
                )
                partitions = (
                    await session.execute(
                        text(
                            "SELECT count(*) FROM pg_inherits i "
                            "JOIN pg_class c ON c.oid = i.inhrelid "
                            "JOIN pg_class p ON p.oid = i.inhparent "
                            "WHERE p.relname IN ('knowledge_fts_index', 'search_vector')"
                        )
                    )
                ).scalar_one()
                hnsw = (
                    await session.execute(
                        text(
                            "SELECT count(*) FROM pg_indexes "
                            "WHERE indexdef ILIKE '%USING hnsw%'"
                        )
                    )
                ).scalar_one()
        finally:
            await engine.dispose()
        expected_tables = {
            table.name
            for table in metadata.tables.values()
            if not table.info.get("view")
        }
        assert expected_tables <= tables
        assert {"v_active_fts_candidates", "v_active_vector_candidates"} <= views
        assert "vector" in extensions
        assert int(partitions) >= 10
        assert int(hnsw) >= 5

    asyncio.run(exercise())


def test_require_head_rejects_partial_revision(postgres_dsn: str) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "82fb073bda77")
                )
                await connection.commit()
        finally:
            await engine.dispose()
        assert await current_revision(postgres_dsn) == "82fb073bda77"
        with pytest.raises(MigrationError, match="Unsupported primary chat schema"):
            await require_head(postgres_dsn)

    asyncio.run(exercise())


def _upgrade_to(
    sync_connection, revision: str, *, cipher: ChatCipher | None = None
) -> None:
    cfg = migration_config()
    cfg.attributes["connection"] = sync_connection
    if cipher is not None:
        cfg.attributes["cipher"] = cipher
    command.upgrade(cfg, revision)


def _downgrade_to(
    sync_connection, revision: str, *, cipher: ChatCipher | None = None
) -> None:
    cfg = migration_config()
    cfg.attributes["connection"] = sync_connection
    if cipher is not None:
        cfg.attributes["cipher"] = cipher
    command.downgrade(cfg, revision)


async def _upgrade_database(
    dsn: str, revision: str, *, cipher: ChatCipher | None = None
) -> None:
    engine = create_engine(dsn)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(
                lambda sync: _upgrade_to(sync, revision, cipher=cipher)
            )
            await connection.commit()
    finally:
        await engine.dispose()


def test_auth_proof_jti_migration_round_trip_and_constraints(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "c4a9e2f7b1d6")
                )
                await connection.commit()
            async with engine.connect() as connection:
                assert not await connection.run_sync(
                    lambda sync: inspect(sync).has_table("auth_proof_jti")
                )

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, REVERSIBLE_HEAD)
                )
                await connection.commit()
            async with engine.connect() as connection:
                columns = {
                    row[0]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'auth_proof_jti'"
                            )
                        )
                    ).all()
                }
                index_name = (
                    await connection.execute(
                        text(
                            "SELECT indexname FROM pg_indexes "
                            "WHERE schemaname = 'public' "
                            "AND tablename = 'auth_proof_jti' "
                            "AND indexname = 'auth_proof_jti_expires_at'"
                        )
                    )
                ).scalar_one_or_none()
                check_name = (
                    await connection.execute(
                        text(
                            "SELECT conname FROM pg_constraint "
                            "WHERE conrelid = 'auth_proof_jti'::regclass "
                            "AND conname = 'auth_proof_jti_expires_check'"
                        )
                    )
                ).scalar_one_or_none()
            assert columns == {
                "jti_hash",
                "device_id",
                "occurred_at",
                "expires_at",
            }
            assert index_name == "auth_proof_jti_expires_at"
            assert check_name == "auth_proof_jti_expires_check"

            async with engine.begin() as connection:
                owner_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO owner (id) VALUES (gen_random_uuid()) "
                            "RETURNING id"
                        )
                    )
                ).scalar_one()
                device_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO device "
                            "(id, owner_id, name, client_type, trust_state) "
                            "VALUES (gen_random_uuid(), :owner, 'Phone', 'browser', "
                            "'pending') RETURNING id"
                        ),
                        {"owner": owner_id},
                    )
                ).scalar_one()
                await connection.execute(
                    text(
                        "INSERT INTO auth_proof_jti "
                        "(jti_hash, device_id, occurred_at, expires_at) "
                        "VALUES (:hash, :device, now(), now() + interval '5 minutes')"
                    ),
                    {"hash": "a" * 64, "device": device_id},
                )
                savepoint = await connection.begin_nested()
                try:
                    with pytest.raises(IntegrityError):
                        await connection.execute(
                            text(
                                "INSERT INTO auth_proof_jti "
                                "(jti_hash, device_id, occurred_at, expires_at) "
                                "VALUES (:hash, :device, now(), now())"
                            ),
                            {"hash": "b" * 64, "device": device_id},
                        )
                finally:
                    await savepoint.rollback()

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "c4a9e2f7b1d6")
                )
                await connection.commit()
            async with engine.begin() as connection:
                await connection.execute(text("DELETE FROM device"))
                await connection.execute(text("DELETE FROM owner"))

            async with engine.connect() as connection:
                assert not await connection.run_sync(
                    lambda sync: inspect(sync).has_table("auth_proof_jti")
                )

            async with engine.connect() as connection:
                await connection.run_sync(lambda sync: _upgrade_to(sync, "head"))
                await connection.commit()
            async with engine.connect() as connection:
                assert await connection.run_sync(
                    lambda sync: inspect(sync).has_table("auth_proof_jti")
                )
                assert not await connection.run_sync(
                    lambda sync: inspect(sync).has_table("auth_state")
                )
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_active_character_migration_backfills_and_guards_invariants(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "c1f4a7d2e9b3")
                )
                await connection.commit()
            async with engine.begin() as connection:
                owner_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO owner (id) VALUES (gen_random_uuid()) "
                            "RETURNING id"
                        )
                    )
                ).scalar_one()
                persona_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO persona (id, owner_id, name, core_version) "
                            "VALUES (gen_random_uuid(), :owner, 'Main', 1) RETURNING id"
                        ),
                        {"owner": owner_id},
                    )
                ).scalar_one()
                await connection.execute(
                    text(
                        "INSERT INTO persona_traits (persona_id, tone) "
                        "VALUES (:persona, 'kind')"
                    ),
                    {"persona": persona_id},
                )
                character_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO character_bundle "
                            "(id, owner_id, persona_id, name, model_id, rig_path) "
                            "VALUES (gen_random_uuid(), :owner, :persona, 'First', "
                            "'iruka', '/models/iruka/rig.json') RETURNING id"
                        ),
                        {"owner": owner_id, "persona": persona_id},
                    )
                ).scalar_one()
                await connection.execute(
                    text(
                        "INSERT INTO conversation "
                        "(id, owner_id, persona_id, character_id, active) "
                        "VALUES (gen_random_uuid(), :owner, :persona, :character, true)"
                    ),
                    {
                        "owner": owner_id,
                        "persona": persona_id,
                        "character": character_id,
                    },
                )
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, REVERSIBLE_HEAD)
                )
                await connection.commit()
            async with engine.connect() as connection:
                row = (
                    await connection.execute(
                        text(
                            "SELECT character_id, bundle_version, generation_id, "
                            "epoch, version FROM active_character "
                            "WHERE owner_id = :owner"
                        ),
                        {"owner": owner_id},
                    )
                ).one()
                assert row.character_id == character_id
                assert row.bundle_version == 1
                assert row.generation_id is not None
                assert row.epoch == 1
                assert row.version == 1

                # character.changed is now an accepted durable owner event type.
                await connection.execute(
                    text(
                        "INSERT INTO realtime_event "
                        "(event_id, owner_id, seq, type, stream_id, trace_id) "
                        "VALUES (gen_random_uuid(), :owner, 1, 'character.changed', "
                        "gen_random_uuid(), gen_random_uuid())"
                    ),
                    {"owner": owner_id},
                )
                await connection.commit()

                async def reject(sql: str, params: dict[str, object]) -> None:
                    savepoint = await connection.begin_nested()
                    try:
                        with pytest.raises(IntegrityError):
                            await connection.execute(text(sql), params)
                    finally:
                        await savepoint.rollback()

                await reject(
                    "UPDATE active_character SET epoch = 0 WHERE owner_id = :owner",
                    {"owner": owner_id},
                )
                await reject(
                    "UPDATE active_character SET bundle_version = 0 "
                    "WHERE owner_id = :owner",
                    {"owner": owner_id},
                )
                await reject(
                    "INSERT INTO character_activation "
                    "(owner_id, idempotency_key, request_hash, character_id, "
                    "bundle_version, generation_id, epoch, active_version) "
                    "VALUES (:owner, gen_random_uuid(), 'short', :character, 1, "
                    "gen_random_uuid(), 1, 1)",
                    {"owner": owner_id, "character": character_id},
                )
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_active_character_migration_downgrade_restores_realtime_types(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await _upgrade_database(postgres_dsn, REVERSIBLE_HEAD)
        engine = create_engine(postgres_dsn)
        try:
            async with engine.begin() as connection:
                owner_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO owner (id) VALUES (gen_random_uuid()) "
                            "RETURNING id"
                        )
                    )
                ).scalar_one()
                await connection.execute(
                    text(
                        "INSERT INTO realtime_event "
                        "(event_id, owner_id, seq, type, stream_id, trace_id) "
                        "VALUES (gen_random_uuid(), :owner, 1, 'character.changed', "
                        "gen_random_uuid(), gen_random_uuid())"
                    ),
                    {"owner": owner_id},
                )
                persona_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO persona (id, owner_id, name, core_version) "
                            "VALUES (gen_random_uuid(), :owner, 'Main', 1) RETURNING id"
                        ),
                        {"owner": owner_id},
                    )
                ).scalar_one()
                await connection.execute(
                    text(
                        "INSERT INTO persona_traits (persona_id, tone) "
                        "VALUES (:persona, 'kind')"
                    ),
                    {"persona": persona_id},
                )
                conversation_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO conversation "
                            "(id, owner_id, persona_id, active) "
                            "VALUES (gen_random_uuid(), :owner, :persona, true) "
                            "RETURNING id"
                        ),
                        {"owner": owner_id, "persona": persona_id},
                    )
                ).scalar_one()
                job_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO chat_job "
                            "(id, conversation_id, input_sequence, idempotency_key, "
                            "trace_id, state) "
                            "VALUES (gen_random_uuid(), :conversation, 1, "
                            "gen_random_uuid(), gen_random_uuid(), 'cancelled') "
                            "RETURNING id"
                        ),
                        {"conversation": conversation_id},
                    )
                ).scalar_one()
                await connection.execute(
                    text(
                        "INSERT INTO chat_outbox "
                        "(event_id, conversation_id, stream_id, seq, type, "
                        "trace_id, error_code) "
                        "VALUES (gen_random_uuid(), :conversation, :job, 1, "
                        "'chat.cancelled', gen_random_uuid(), "
                        "'character_switched')"
                    ),
                    {"conversation": conversation_id, "job": job_id},
                )
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "c1f4a7d2e9b3")
                )
                await connection.commit()
            async with engine.connect() as connection:
                tables = await connection.run_sync(
                    lambda sync: set(inspect(sync).get_table_names())
                )
                assert "active_character" not in tables
                assert "character_activation" not in tables
                remaining = (
                    await connection.execute(
                        text(
                            "SELECT count(*) FROM realtime_event "
                            "WHERE type = 'character.changed'"
                        )
                    )
                ).scalar_one()
                assert remaining == 0
                cleared = (
                    await connection.execute(
                        text(
                            "SELECT error_code FROM chat_outbox "
                            "WHERE type = 'chat.cancelled'"
                        )
                    )
                ).scalar_one()
                assert cleared is None
                savepoint = await connection.begin_nested()
                try:
                    with pytest.raises(IntegrityError):
                        await connection.execute(
                            text(
                                "INSERT INTO realtime_event "
                                "(event_id, owner_id, seq, type, stream_id, trace_id) "
                                "VALUES (gen_random_uuid(), :owner, 2, "
                                "'character.changed', gen_random_uuid(), "
                                "gen_random_uuid())"
                            ),
                            {"owner": owner_id},
                        )
                finally:
                    await savepoint.rollback()
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_context_capture_tombstone_migration_accepts_and_removes_entity_type(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        insert_capture_tombstone = text(
            "INSERT INTO deletion_tombstone "
            "(entity_type, entity_id, deleted_at, scope_kind, version, "
            "propagation_state) VALUES "
            "('context_capture', gen_random_uuid(), now(), 'owner_shared', 1, "
            "'propagated')"
        )
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "b6f1d9a3c8e2")
                )
                await connection.commit()
            async with engine.begin() as connection:
                savepoint = await connection.begin_nested()
                try:
                    with pytest.raises(IntegrityError):
                        await connection.execute(insert_capture_tombstone)
                finally:
                    await savepoint.rollback()
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, REVERSIBLE_HEAD)
                )
                await connection.commit()
            async with engine.begin() as connection:
                await connection.execute(insert_capture_tombstone)
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "b6f1d9a3c8e2")
                )
                await connection.commit()
            async with engine.begin() as connection:
                remaining = (
                    await connection.execute(
                        text(
                            "SELECT count(*) FROM deletion_tombstone "
                            "WHERE entity_type = 'context_capture'"
                        )
                    )
                ).scalar_one()
                assert remaining == 0
                savepoint = await connection.begin_nested()
                try:
                    with pytest.raises(IntegrityError):
                        await connection.execute(insert_capture_tombstone)
                finally:
                    await savepoint.rollback()
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, REVERSIBLE_HEAD)
                )
                await connection.commit()
            async with engine.begin() as connection:
                await connection.execute(insert_capture_tombstone)
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_require_head_rejects_legacy_schema_without_alembic_history(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text("CREATE TABLE schema_version (version integer PRIMARY KEY)")
                )
                await connection.execute(text("INSERT INTO schema_version VALUES (19)"))
        finally:
            await engine.dispose()
        with pytest.raises(MigrationError):
            await require_head(postgres_dsn)

    asyncio.run(exercise())


def test_migration_directory_resolves_repository_path() -> None:
    directory = migration_directory()
    assert (directory / "versions").is_dir()
    assert (directory / "env.py").is_file()


def test_schema_metadata_covers_owner_table() -> None:
    owner_table = metadata.tables["owner"]
    assert {column.name for column in owner_table.columns} >= {"id", "created_at"}
    assert select(owner_table).limit(1) is not None


def test_schema_metadata_drops_widget_placement() -> None:
    for table_name, constraint_name in (
        ("widget_instance", "widget_instance_placement_check"),
        ("widget_registry", "widget_registry_placement_check"),
    ):
        table = metadata.tables[table_name]
        assert "placement" not in table.c
        assert constraint_name not in {c.name for c in table.constraints}


def test_owner_event_sequence_defaults_zero_and_rejects_negative(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(postgres_dsn)
        try:
            async with engine.begin() as connection:
                owner_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO owner (id) VALUES (gen_random_uuid()) "
                            "RETURNING id"
                        )
                    )
                ).scalar_one()
                default_sequence = (
                    await connection.execute(
                        text("SELECT event_sequence FROM owner WHERE id = :id"),
                        {"id": owner_id},
                    )
                ).scalar_one()
                assert default_sequence == 0
                savepoint = await connection.begin_nested()
                try:
                    with pytest.raises(IntegrityError):
                        await connection.execute(
                            text("UPDATE owner SET event_sequence = -1 WHERE id = :id"),
                            {"id": owner_id},
                        )
                finally:
                    await savepoint.rollback()
                updated = (
                    await connection.execute(
                        text(
                            "UPDATE owner SET event_sequence = event_sequence + 1 "
                            "WHERE id = :id RETURNING event_sequence"
                        ),
                        {"id": owner_id},
                    )
                ).scalar_one()
                assert updated == 1
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_realtime_event_schema_enforces_stream_invariants(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(postgres_dsn)
        try:
            async with engine.begin() as connection:
                owner_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO owner (id) VALUES (gen_random_uuid()) "
                            "RETURNING id"
                        )
                    )
                ).scalar_one()

                async def insert_event(**overrides: object) -> None:
                    values: dict[str, object] = {
                        "seq": 1,
                        "schema_version": 1,
                        "type": "notification.created",
                        "payload": "{}",
                        "dedup_key": None,
                    }
                    values.update(overrides)
                    await connection.execute(
                        text(
                            "INSERT INTO realtime_event "
                            "(event_id, owner_id, seq, schema_version, type, "
                            "stream_id, trace_id, payload, dedup_key) VALUES "
                            "(gen_random_uuid(), :owner_id, :seq, :schema_version, "
                            ":type, gen_random_uuid(), gen_random_uuid(), "
                            "CAST(:payload AS jsonb), :dedup_key)"
                        ),
                        {"owner_id": owner_id, **values},
                    )

                async def reject_insert(**overrides: object) -> None:
                    savepoint = await connection.begin_nested()
                    try:
                        with pytest.raises(IntegrityError):
                            await insert_event(**overrides)
                    finally:
                        await savepoint.rollback()

                await connection.execute(
                    text(
                        "INSERT INTO realtime_event "
                        "(event_id, owner_id, seq, type, stream_id, trace_id) "
                        "VALUES (gen_random_uuid(), :owner_id, 1, "
                        "'notification.created', gen_random_uuid(), "
                        "gen_random_uuid())"
                    ),
                    {"owner_id": owner_id},
                )
                defaults = (
                    await connection.execute(
                        text(
                            "SELECT schema_version, payload FROM realtime_event "
                            "WHERE owner_id = :owner_id AND seq = 1"
                        ),
                        {"owner_id": owner_id},
                    )
                ).one()
                assert defaults.schema_version == 1
                assert defaults.payload == {}

                await insert_event(seq=2, dedup_key="dedup-1")
                await reject_insert(seq=3, type="unknown.event")
                await reject_insert(seq=0)
                await reject_insert(seq=5, payload="[]")
                await reject_insert(seq=6, dedup_key="")
                await reject_insert(seq=7, schema_version=2)
                await reject_insert(seq=2, type="emotion.updated")
                await reject_insert(seq=8, dedup_key="dedup-1")

                await insert_event(seq=9, dedup_key=None)
                await insert_event(seq=10, dedup_key=None)
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_attachment_file_storage_migration_round_trip_and_constraints(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "f4c2b8e6a1d9")
                )
                await connection.commit()
            async with engine.begin() as connection:
                owner_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO owner (id) VALUES (gen_random_uuid()) "
                            "RETURNING id"
                        )
                    )
                ).scalar_one()
                legacy_ref = uuid4()
                await connection.execute(
                    text(
                        "INSERT INTO attachment_blob "
                        "(ref, owner_id, content_cipher, key_version) "
                        "VALUES (:ref, :owner, :cipher, 1)"
                    ),
                    {
                        "ref": legacy_ref,
                        "owner": owner_id,
                        "cipher": b"legacy-cipher",
                    },
                )

            async with engine.connect() as connection:
                await connection.run_sync(lambda sync: _upgrade_to(sync, "head"))
                await connection.commit()

            insert_sql = (
                "INSERT INTO attachment_blob "
                "(ref, owner_id, content_cipher, key_version, storage_adapter, "
                "storage_key, storage_fingerprint, storage_state) VALUES "
                "(:ref, :owner, :cipher, 1, :adapter, :key, :fingerprint, :state)"
            )

            async with engine.begin() as connection:

                async def insert_blob(
                    ref: UUID,
                    *,
                    cipher: bytes | None = None,
                    adapter: str | None = "system_file_io",
                    key: str | None = "attachments/owner/ref",
                    fingerprint: str | None = "system_file_io:fingerprint",
                    state: str = "stored",
                ) -> None:
                    await connection.execute(
                        text(insert_sql),
                        {
                            "ref": ref,
                            "owner": owner_id,
                            "cipher": cipher,
                            "adapter": adapter,
                            "key": key,
                            "fingerprint": fingerprint,
                            "state": state,
                        },
                    )

                async def reject_blob(
                    *,
                    cipher: bytes | None = None,
                    adapter: str | None = "system_file_io",
                    key: str | None = "attachments/owner/ref",
                    fingerprint: str | None = "system_file_io:fingerprint",
                    state: str = "stored",
                ) -> None:
                    savepoint = await connection.begin_nested()
                    try:
                        with pytest.raises(IntegrityError):
                            await insert_blob(
                                uuid4(),
                                cipher=cipher,
                                adapter=adapter,
                                key=key,
                                fingerprint=fingerprint,
                                state=state,
                            )
                    finally:
                        await savepoint.rollback()

                legacy = (
                    await connection.execute(
                        text(
                            "SELECT storage_state, storage_adapter, storage_key, "
                            "storage_fingerprint, content_cipher "
                            "FROM attachment_blob WHERE ref = :ref"
                        ),
                        {"ref": legacy_ref},
                    )
                ).one()
                assert legacy.storage_state == "stored"
                assert legacy.storage_adapter is None
                assert legacy.storage_key is None
                assert legacy.storage_fingerprint is None
                assert legacy.content_cipher == b"legacy-cipher"

                for state in ("pending", "stored", "pending_delete"):
                    await insert_blob(uuid4(), state=state)

                # Partial storage pointer pairs are rejected.
                await reject_blob(
                    cipher=b"x",
                    adapter="system_file_io",
                    key=None,
                    fingerprint=None,
                )
                await reject_blob(
                    cipher=b"x",
                    adapter="system_file_io",
                    key="attachments/owner/ref",
                    fingerprint=None,
                )
                # A row without either ciphertext or a storage pointer is rejected.
                await reject_blob(cipher=None, adapter=None, key=None, fingerprint=None)
                # pending / pending_delete require complete storage fields.
                await reject_blob(
                    cipher=b"x",
                    adapter=None,
                    key=None,
                    fingerprint=None,
                    state="pending",
                )
                await reject_blob(
                    cipher=b"x",
                    adapter=None,
                    key=None,
                    fingerprint=None,
                    state="pending_delete",
                )
                # Unknown storage states are rejected.
                await reject_blob(
                    cipher=b"x",
                    state="unknown",
                )

            # Provider-only rows block the lossy downgrade.
            async with engine.connect() as connection:
                with pytest.raises(RuntimeError, match="reverse-copied"):
                    await connection.run_sync(
                        lambda sync: _downgrade_to(sync, "f4c2b8e6a1d9")
                    )
                await connection.rollback()

            async with engine.begin() as connection:
                await connection.execute(
                    text("DELETE FROM attachment_blob WHERE content_cipher IS NULL")
                )

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "f4c2b8e6a1d9")
                )
                await connection.commit()

            async with engine.connect() as connection:
                columns = {
                    row[0]: row[1]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT column_name, is_nullable "
                                "FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'attachment_blob'"
                            )
                        )
                    ).all()
                }
                restored = (
                    await connection.execute(
                        text(
                            "SELECT content_cipher FROM attachment_blob "
                            "WHERE ref = :ref"
                        ),
                        {"ref": legacy_ref},
                    )
                ).scalar_one()
            assert columns["content_cipher"] == "NO"
            for dropped in (
                "storage_adapter",
                "storage_key",
                "storage_fingerprint",
                "storage_state",
            ):
                assert dropped not in columns
            assert restored == b"legacy-cipher"

            async with engine.connect() as connection:
                await connection.run_sync(lambda sync: _upgrade_to(sync, "head"))
                await connection.commit()
            async with engine.begin() as connection:
                await connection.execute(
                    text("DELETE FROM attachment_blob WHERE owner_id = :owner"),
                    {"owner": owner_id},
                )
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_alembic_schema_matches_legacy_sql_baseline(postgres_dsn: str) -> None:
    import hashlib
    import json
    from pathlib import Path

    baseline_path = Path(__file__).parent / "fixtures" / "sql_baseline_schema.json"
    baseline = json.loads(baseline_path.read_text(encoding="utf-8"))

    async def exercise() -> None:
        await apply_migrations(postgres_dsn)
        engine = create_engine(
            postgres_dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0
        )
        try:
            async with engine.connect() as connection:
                tables = [
                    row[0]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT tablename FROM pg_tables "
                                "WHERE schemaname='public' AND tablename <> 'alembic_version' "
                                "ORDER BY tablename"
                            )
                        )
                    ).all()
                ]
                views = [
                    row[0]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT table_name FROM information_schema.views "
                                "WHERE table_schema='public' ORDER BY table_name"
                            )
                        )
                    ).all()
                ]
                extensions = [
                    row[0]
                    for row in (
                        await connection.execute(
                            text("SELECT extname FROM pg_extension ORDER BY extname")
                        )
                    ).all()
                ]
                constraints = sorted(
                    [row[0], row[1], row[2]]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT c.conname, t.relname, pg_get_constraintdef(c.oid) "
                                "FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid "
                                "JOIN pg_namespace n ON n.oid=t.relnamespace "
                                "WHERE n.nspname='public' AND t.relname <> 'alembic_version'"
                            )
                        )
                    ).all()
                )
                indexes = sorted(
                    [row[0], row[1], row[2]]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT indexname, tablename, indexdef FROM pg_indexes "
                                "WHERE schemaname='public' AND tablename <> 'alembic_version'"
                            )
                        )
                    ).all()
                )
                columns = sorted(
                    [row[0], row[1], row[2], row[3], row[4]]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT table_name, column_name, data_type, is_nullable, "
                                "column_default FROM information_schema.columns "
                                "WHERE table_schema='public' AND table_name <> 'alembic_version'"
                            )
                        )
                    ).all()
                )
        finally:
            await engine.dispose()
        assert tables == baseline["tables"]
        assert views == baseline["views"]
        assert extensions == baseline["extensions"]
        assert [[c[0], c[1]] for c in constraints] == baseline["constraints"]
        assert [[i[0], i[1]] for i in indexes] == baseline["indexes"]
        assert [[c[0], c[1], c[2], c[3]] for c in columns] == baseline["columns"]
        canonical = json.dumps(
            {
                "constraints": constraints,
                "indexes": indexes,
                "columns": columns,
            },
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        assert digest == baseline["definitions_digest"]

    asyncio.run(exercise())


def test_apply_migrations_adopts_legacy_schema_version_history(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "6e19d47974b1")
                )
                await connection.commit()
            async with engine.begin() as connection:
                await connection.execute(text("DROP TABLE alembic_version"))
                await connection.execute(
                    text(
                        "CREATE TABLE schema_version ("
                        "version integer PRIMARY KEY, "
                        "applied_at timestamptz NOT NULL DEFAULT now())"
                    )
                )
                await connection.execute(
                    text(
                        "INSERT INTO schema_version(version) "
                        "SELECT generate_series(1, 17)"
                    )
                )
        finally:
            await engine.dispose()
        assert await current_revision(postgres_dsn) is None
        assert await apply_migrations(postgres_dsn) == [head_revision()]
        assert await current_revision(postgres_dsn) == head_revision()
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                tables = await connection.run_sync(
                    lambda sync: set(inspect(sync).get_table_names())
                )
        finally:
            await engine.dispose()
        assert {"integration", "message_part"} <= tables

    asyncio.run(exercise())


def test_apply_migrations_rejects_unmapped_legacy_schema_version(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "CREATE TABLE schema_version ("
                        "version integer PRIMARY KEY, "
                        "applied_at timestamptz NOT NULL DEFAULT now())"
                    )
                )
                await connection.execute(
                    text("INSERT INTO schema_version(version) VALUES (1), (3)")
                )
        finally:
            await engine.dispose()
        with pytest.raises(MigrationError, match="not contiguous"):
            await apply_migrations(postgres_dsn)

    asyncio.run(exercise())


def test_apply_migrations_warns_on_already_existing_objects(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(
                    lambda sync: metadata.tables["owner"].create(sync)
                )
        finally:
            await engine.dispose()
        assert await apply_migrations(postgres_dsn) == [head_revision()]
        assert await current_revision(postgres_dsn) == head_revision()

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ('relation "owner" already exists', True),
        ('relation "owner" does not exist', True),
        ("column not exists", True),
        (
            'column "version" is of type integer but expression is of type text',
            False,
        ),
        ("column type mismatch", False),
        ("cannot cast automatically to type integer", False),
    ],
)
def test_is_ignorable_migration_error(message: str, expected: bool) -> None:
    assert _is_ignorable_migration_error(RuntimeError(message)) is expected


def test_is_ignorable_migration_error_keeps_type_mismatch_sqlstate_fatal() -> None:
    class TypeMismatchError(RuntimeError):
        orig = SimpleNamespace(sqlstate="42804")

    assert (
        _is_ignorable_migration_error(TypeMismatchError("relation already exists"))
        is False
    )


def test_context_capture_limits_migration_backfills_and_enforces_checks(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "e2c7a9d4f1b8")
                )
                await connection.commit()
            async with engine.begin() as connection:
                owner_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO owner (id) VALUES (gen_random_uuid()) "
                            "RETURNING id"
                        )
                    )
                ).scalar_one()
                legacy_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO context_capture ("
                            "id, owner_id, stream_kind, stream_id, turn_id, "
                            "trace_id, request_id, model, core_prompt_version, "
                            "prompt_hash, outcome, started_at, ended_at, "
                            "components_cipher, key_version"
                            ") VALUES ("
                            "gen_random_uuid(), :owner, 'conversation', "
                            "gen_random_uuid(), gen_random_uuid(), "
                            "gen_random_uuid(), gen_random_uuid(), "
                            "'synthetic-model', 1, repeat('a', 64), 'succeeded', "
                            "now(), now(), :cipher, 1"
                            ") RETURNING id"
                        ),
                        {"owner": owner_id, "cipher": b"\x01\x02\x03"},
                    )
                ).scalar_one()
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, REVERSIBLE_HEAD)
                )
                await connection.commit()
            async with engine.begin() as connection:
                row = (
                    await connection.execute(
                        text(
                            "SELECT capture_status, missing_reason, truncated, "
                            "truncation_reason, stored_bytes "
                            "FROM context_capture WHERE id = :id"
                        ),
                        {"id": legacy_id},
                    )
                ).one()
                assert row.capture_status == "captured"
                assert row.missing_reason is None
                assert row.truncated is False
                assert row.truncation_reason is None
                assert row.stored_bytes == 3

                insert_sql = (
                    "INSERT INTO context_capture ("
                    "id, owner_id, stream_kind, stream_id, turn_id, trace_id, "
                    "request_id, model, core_prompt_version, prompt_hash, "
                    "outcome, started_at, ended_at, components_cipher, "
                    "key_version, capture_status, missing_reason, truncated, "
                    "truncation_reason, stored_bytes"
                    ") VALUES ("
                    "gen_random_uuid(), :owner, 'conversation', "
                    "gen_random_uuid(), gen_random_uuid(), gen_random_uuid(), "
                    "gen_random_uuid(), 'synthetic-model', 1, repeat('b', 64), "
                    "'succeeded', now(), now(), :cipher, :key_version, "
                    ":capture_status, :missing_reason, :truncated, "
                    ":truncation_reason, :stored_bytes)"
                )

                async def reject(values: dict[str, object]) -> None:
                    params: dict[str, object] = {
                        "owner": owner_id,
                        "cipher": b"\x01",
                        "key_version": 1,
                        "capture_status": "captured",
                        "missing_reason": None,
                        "truncated": False,
                        "truncation_reason": None,
                        "stored_bytes": 1,
                    }
                    params.update(values)
                    savepoint = await connection.begin_nested()
                    try:
                        with pytest.raises(IntegrityError):
                            await connection.execute(text(insert_sql), params)
                    finally:
                        await savepoint.rollback()

                await connection.execute(
                    text(insert_sql),
                    {
                        "owner": owner_id,
                        "cipher": None,
                        "key_version": None,
                        "capture_status": "missing",
                        "missing_reason": "write_failed",
                        "truncated": False,
                        "truncation_reason": None,
                        "stored_bytes": 0,
                    },
                )
                await reject(
                    {
                        "capture_status": "missing",
                        "cipher": None,
                        "key_version": None,
                        "stored_bytes": 0,
                    }
                )
                await reject({"truncated": True})
                await reject({"stored_bytes": 0})
                await reject({"key_version": 0})
                await reject(
                    {
                        "truncated": True,
                        "truncation_reason": "other_reason",
                    }
                )
                await reject(
                    {
                        "capture_status": "missing",
                        "cipher": None,
                        "key_version": None,
                        "stored_bytes": 0,
                        "truncated": True,
                        "truncation_reason": "step_size_limit",
                    }
                )
                await reject({"capture_status": "unknown"})
                await reject(
                    {
                        "capture_status": "missing",
                        "missing_reason": "write_failed",
                        "cipher": b"\x01",
                        "key_version": 1,
                        "stored_bytes": 1,
                    }
                )
                await connection.commit()
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_context_capture_limits_migration_downgrade_removes_missing_rows(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        await _upgrade_database(postgres_dsn, REVERSIBLE_HEAD)
        engine = create_engine(postgres_dsn)
        try:
            async with engine.begin() as connection:
                owner_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO owner (id) VALUES (gen_random_uuid()) "
                            "RETURNING id"
                        )
                    )
                ).scalar_one()
                captured_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO context_capture ("
                            "id, owner_id, stream_kind, stream_id, turn_id, "
                            "trace_id, request_id, model, core_prompt_version, "
                            "prompt_hash, outcome, started_at, ended_at, "
                            "components_cipher, key_version, capture_status, "
                            "stored_bytes"
                            ") VALUES ("
                            "gen_random_uuid(), :owner, 'conversation', "
                            "gen_random_uuid(), gen_random_uuid(), "
                            "gen_random_uuid(), gen_random_uuid(), "
                            "'synthetic-model', 1, repeat('c', 64), 'succeeded', "
                            "now(), now(), :cipher, 1, 'captured', 3"
                            ") RETURNING id"
                        ),
                        {"owner": owner_id, "cipher": b"\x01\x02\x03"},
                    )
                ).scalar_one()
                await connection.execute(
                    text(
                        "INSERT INTO context_capture ("
                        "id, owner_id, stream_kind, stream_id, turn_id, "
                        "trace_id, request_id, model, core_prompt_version, "
                        "prompt_hash, outcome, started_at, ended_at, "
                        "capture_status, missing_reason, stored_bytes"
                        ") VALUES ("
                        "gen_random_uuid(), :owner, 'conversation', "
                        "gen_random_uuid(), gen_random_uuid(), "
                        "gen_random_uuid(), gen_random_uuid(), "
                        "'synthetic-model', 1, repeat('d', 64), 'succeeded', "
                        "now(), now(), 'missing', 'store_unavailable', 0"
                        ")"
                    ),
                    {"owner": owner_id},
                )
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "e2c7a9d4f1b8")
                )
                await connection.commit()
            async with engine.begin() as connection:
                remaining = (
                    (await connection.execute(text("SELECT id FROM context_capture")))
                    .scalars()
                    .all()
                )
                assert remaining == [captured_id]
                columns = (
                    (
                        await connection.execute(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema='public' "
                                "AND table_name='context_capture'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                for dropped in (
                    "capture_status",
                    "missing_reason",
                    "truncated",
                    "truncation_reason",
                    "stored_bytes",
                ):
                    assert dropped not in columns
                savepoint = await connection.begin_nested()
                try:
                    with pytest.raises(IntegrityError):
                        await connection.execute(
                            text(
                                "INSERT INTO context_capture ("
                                "id, owner_id, stream_kind, stream_id, turn_id, "
                                "trace_id, request_id, model, core_prompt_version, "
                                "prompt_hash, outcome, started_at, ended_at, "
                                "components_cipher, key_version"
                                ") VALUES ("
                                "gen_random_uuid(), :owner, 'conversation', "
                                "gen_random_uuid(), gen_random_uuid(), "
                                "gen_random_uuid(), gen_random_uuid(), "
                                "'synthetic-model', 1, repeat('e', 64), 'succeeded', "
                                "now(), now(), NULL, NULL"
                                ")"
                            ),
                            {"owner": owner_id},
                        )
                finally:
                    await savepoint.rollback()
                savepoint = await connection.begin_nested()
                try:
                    with pytest.raises(IntegrityError):
                        await connection.execute(
                            text(
                                "INSERT INTO context_capture ("
                                "id, owner_id, stream_kind, stream_id, turn_id, "
                                "trace_id, request_id, model, core_prompt_version, "
                                "prompt_hash, outcome, started_at, ended_at, "
                                "components_cipher, key_version"
                                ") VALUES ("
                                "gen_random_uuid(), :owner, 'conversation', "
                                "gen_random_uuid(), gen_random_uuid(), "
                                "gen_random_uuid(), gen_random_uuid(), "
                                "'synthetic-model', 1, repeat('f', 64), 'succeeded', "
                                "now(), now(), :cipher, 0"
                                ")"
                            ),
                            {"owner": owner_id, "cipher": b"\x01"},
                        )
                finally:
                    await savepoint.rollback()
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_chat_submission_tombstone_migration_scrubs_orphans_and_restores_not_null(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        persona_id = uuid4()
        conversation_id = uuid4()
        turn_id = uuid4()
        normal_key = uuid4()
        orphan_key = uuid4()
        normal_hash = b"normal-request-hash"
        orphan_hash = b"orphan-request-hash"
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "f9c2e4a7b1d3")
                )
                await connection.commit()
            async with engine.begin() as connection:
                await connection.execute(
                    text("INSERT INTO owner (id) VALUES (:owner)"),
                    {"owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO persona (id, owner_id, name, core_version) "
                        "VALUES (:persona, :owner, 'Main', 1)"
                    ),
                    {"persona": persona_id, "owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO conversation "
                        "(id, owner_id, persona_id, active) "
                        "VALUES (:conversation, :owner, :persona, true)"
                    ),
                    {
                        "conversation": conversation_id,
                        "owner": owner_id,
                        "persona": persona_id,
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO chat_job "
                        "(id, conversation_id, input_sequence, idempotency_key, "
                        "trace_id, state) "
                        "VALUES (:turn, :conversation, 1, :idempotency, :trace, "
                        "'queued')"
                    ),
                    {
                        "turn": turn_id,
                        "conversation": conversation_id,
                        "idempotency": normal_key,
                        "trace": uuid4(),
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO chat_submission "
                        "(owner_id, idempotency_key, conversation_id, turn_id, "
                        "request_hash) "
                        "VALUES (:owner, :key, :conversation, :turn, :hash), "
                        "(:owner, :orphan_key, :orphan_conversation, "
                        ":orphan_turn, :orphan_hash)"
                    ),
                    {
                        "owner": owner_id,
                        "key": normal_key,
                        "conversation": conversation_id,
                        "turn": turn_id,
                        "hash": normal_hash,
                        "orphan_key": orphan_key,
                        "orphan_conversation": uuid4(),
                        "orphan_turn": uuid4(),
                        "orphan_hash": orphan_hash,
                    },
                )

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "b8e4f1a6c2d9")
                )
                await connection.commit()

            async with engine.connect() as connection:
                rows = {
                    row.idempotency_key: row
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT idempotency_key, conversation_id, turn_id, "
                                "request_hash FROM chat_submission "
                                "WHERE owner_id = :owner"
                            ),
                            {"owner": owner_id},
                        )
                    ).all()
                }
                nullable = {
                    row.column_name: row.is_nullable
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT column_name, is_nullable "
                                "FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'chat_submission' "
                                "AND column_name IN "
                                "('conversation_id', 'turn_id')"
                            )
                        )
                    ).all()
                }
            assert set(rows) == {normal_key, orphan_key}
            normal = rows[normal_key]
            assert bytes(normal.request_hash) == normal_hash
            assert normal.conversation_id == conversation_id
            assert normal.turn_id == turn_id
            orphan = rows[orphan_key]
            assert bytes(orphan.request_hash) == b""
            assert orphan.conversation_id is None
            assert orphan.turn_id is None
            assert nullable == {"conversation_id": "YES", "turn_id": "YES"}

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "f9c2e4a7b1d3")
                )
                await connection.commit()

            async with engine.connect() as connection:
                rows = {
                    row.idempotency_key: row
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT idempotency_key, conversation_id, turn_id, "
                                "request_hash FROM chat_submission "
                                "WHERE owner_id = :owner"
                            ),
                            {"owner": owner_id},
                        )
                    ).all()
                }
                nullable = {
                    row.column_name: row.is_nullable
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT column_name, is_nullable "
                                "FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'chat_submission' "
                                "AND column_name IN "
                                "('conversation_id', 'turn_id')"
                            )
                        )
                    ).all()
                }
            assert set(rows) == {normal_key}
            normal = rows[normal_key]
            assert bytes(normal.request_hash) == normal_hash
            assert normal.conversation_id == conversation_id
            assert normal.turn_id == turn_id
            assert nullable == {"conversation_id": "NO", "turn_id": "NO"}

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, REVERSIBLE_HEAD)
                )
                await connection.commit()

            async with engine.begin() as connection:
                remaining = (
                    await connection.execute(
                        text(
                            "SELECT count(*) FROM chat_submission "
                            "WHERE owner_id = :owner"
                        ),
                        {"owner": owner_id},
                    )
                ).scalar_one()
            assert remaining == 1
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_drop_widget_placement_migration_preserves_widgets_and_restores_on_downgrade(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        cipher = ChatCipher({1: token_bytes(32)}, active_version=1)

        def encrypt_field(value: object, binding: bytes) -> bytes:
            encoded = (
                value
                if isinstance(value, str)
                else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            )
            return cipher.encrypt(encoded, binding)[0]

        owner_id = uuid4()
        persona_id = uuid4()
        conversation_id = uuid4()
        job_id = uuid4()
        message_id = uuid4()
        text_part_id = uuid4()
        template_part_id = uuid4()
        guideline_part_id = uuid4()
        integration_id = uuid4()

        message_text = "위젯 응답"
        template_html = "<section><p>ok</p></section>"
        template_source = "<section><p>{{ state }}</p></section>"
        template_data = {"state": "ok"}
        template_hash = "a" * 64
        guideline_html = "<p>guide</p>"
        guideline_source = {
            "guideline": "Render a compact table.",
            "source": {"rows": [{"name": "cpu", "value": 42}]},
        }
        guideline_data = {"rows": [{"name": "cpu", "value": 42}]}
        guideline_hash = "c" * 64

        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "b8e4f1a6c2d9")
                )
                await connection.commit()

            message_cipher, _ = cipher.encrypt(message_text, message_id.bytes)
            text_cipher, _ = cipher.encrypt(message_text, text_part_id.bytes)

            async with engine.begin() as connection:
                await connection.execute(
                    text("INSERT INTO owner (id) VALUES (:owner)"),
                    {"owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO persona (id, owner_id, name, core_version) "
                        "VALUES (:persona, :owner, 'Main', 1)"
                    ),
                    {"persona": persona_id, "owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO conversation "
                        "(id, owner_id, persona_id, active) "
                        "VALUES (:conversation, :owner, :persona, true)"
                    ),
                    {
                        "conversation": conversation_id,
                        "owner": owner_id,
                        "persona": persona_id,
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO chat_job "
                        "(id, conversation_id, input_sequence, idempotency_key, "
                        "trace_id, state) "
                        "VALUES (:job, :conversation, 1, :idempotency, :trace, "
                        "'succeeded')"
                    ),
                    {
                        "job": job_id,
                        "conversation": conversation_id,
                        "idempotency": uuid4(),
                        "trace": uuid4(),
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO message "
                        "(id, conversation_id, turn_id, sequence, role, "
                        "content_cipher, key_version) "
                        "VALUES (:message, :conversation, :job, 1, 'assistant', "
                        ":content, 1)"
                    ),
                    {
                        "message": message_id,
                        "conversation": conversation_id,
                        "job": job_id,
                        "content": message_cipher,
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO message_part "
                        "(id, message_id, position, part_type, "
                        "text_or_ref_cipher, key_version) "
                        "VALUES (:id, :message, 0, 'text', :cipher, 1)"
                    ),
                    {
                        "id": text_part_id,
                        "message": message_id,
                        "cipher": text_cipher,
                    },
                )

                async def insert_widget_part(
                    *,
                    part_id: UUID,
                    position: int,
                    widget_id: str,
                    render_mode: str,
                    placement: str,
                    template_hash_value: str,
                    html: str,
                    source: object,
                    data: object,
                    widget_version: int,
                ) -> None:
                    html_cipher, key_version = cipher.encrypt(html, part_id.bytes)
                    source_cipher = encrypt_field(source, part_id.bytes)
                    data_cipher = encrypt_field(data, part_id.bytes)
                    await connection.execute(
                        text(
                            "INSERT INTO message_part "
                            "(id, message_id, position, part_type, "
                            "rendered_html_cipher, source_spec_cipher, "
                            "data_cipher, widget_version, key_version, "
                            "render_status) "
                            "VALUES (:id, :message, :position, 'widget', "
                            ":html, :source, :data, :widget_version, "
                            ":key_version, 'succeeded')"
                        ),
                        {
                            "id": part_id,
                            "message": message_id,
                            "position": position,
                            "html": html_cipher,
                            "source": source_cipher,
                            "data": data_cipher,
                            "widget_version": widget_version,
                            "key_version": key_version,
                        },
                    )
                    await connection.execute(
                        text(
                            "INSERT INTO widget_instance "
                            "(message_part_id, widget_id, template_hash, "
                            "render_mode, placement, sanitized_html_cipher, "
                            "source_cipher, data_cipher, key_version) "
                            "VALUES (:part, :widget, :hash, :mode, :placement, "
                            ":html, :source, :data, :key_version)"
                        ),
                        {
                            "part": part_id,
                            "widget": widget_id,
                            "hash": template_hash_value,
                            "mode": render_mode,
                            "placement": placement,
                            "html": html_cipher,
                            "source": source_cipher,
                            "data": data_cipher,
                            "key_version": key_version,
                        },
                    )

                await insert_widget_part(
                    part_id=template_part_id,
                    position=1,
                    widget_id="card",
                    render_mode="template",
                    placement="inline",
                    template_hash_value=template_hash,
                    html=template_html,
                    source=template_source,
                    data=template_data,
                    widget_version=2,
                )
                await insert_widget_part(
                    part_id=guideline_part_id,
                    position=2,
                    widget_id="guide",
                    render_mode="guideline",
                    placement="screen",
                    template_hash_value=guideline_hash,
                    html=guideline_html,
                    source=guideline_source,
                    data=guideline_data,
                    widget_version=3,
                )
                await connection.execute(
                    text(
                        "INSERT INTO integration "
                        "(id, owner_id, label, kind, endpoint, widget_enabled, "
                        "created_at, updated_at) "
                        "VALUES (:integration, :owner, 'monitoring', 'mcp_http', "
                        "'https://mcp.example.test/mcp', true, now(), now())"
                    ),
                    {"integration": integration_id, "owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO widget_registry "
                        "(integration_id, widget_id, version, mode, "
                        "template_or_guideline, template_hash, params_schema, "
                        "placement, enabled) "
                        "VALUES (:integration, 'card', 2, 'template', "
                        "'<p>{{ state }}</p>', :hash, '{}'::jsonb, 'inline', true), "
                        "(:integration, 'guide', 1, 'guideline', "
                        "'Render a compact table.', :guideline_hash, "
                        "'{\"type\":\"object\"}'::jsonb, 'screen', true)"
                    ),
                    {
                        "integration": integration_id,
                        "hash": template_hash,
                        "guideline_hash": guideline_hash,
                    },
                )

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, REVERSIBLE_HEAD)
                )
                await connection.commit()

            async with engine.connect() as connection:
                columns = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT table_name || '.' || column_name "
                                "FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name IN "
                                "('widget_instance', 'widget_registry')"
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
                                "WHERE conrelid IN ("
                                "'widget_instance'::regclass, "
                                "'widget_registry'::regclass)"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            assert "widget_instance.placement" not in columns
            assert "widget_registry.placement" not in columns
            assert "widget_instance_placement_check" not in constraints
            assert "widget_registry_placement_check" not in constraints

            sessions = create_sessionmaker(engine)
            chat = PostgresChat(sessions, cipher)
            messages = await chat.messages(owner_id, 0, 10)
            assert [item.text for item in messages] == [message_text]
            widget_parts = [
                part for part in messages[0].parts if isinstance(part, WidgetPart)
            ]
            assert [part.widget_id for part in widget_parts] == ["card", "guide"]
            assert [part.mode for part in widget_parts] == ["template", "guideline"]
            assert [part.html for part in widget_parts] == [
                template_html,
                guideline_html,
            ]
            assert [part.template_hash for part in widget_parts] == [
                template_hash,
                guideline_hash,
            ]
            assert [part.widget_version for part in widget_parts] == [2, 3]

            expected_payloads = (
                (
                    template_part_id,
                    "card",
                    "template",
                    template_hash,
                    template_html,
                    template_source,
                    template_data,
                    2,
                ),
                (
                    guideline_part_id,
                    "guide",
                    "guideline",
                    guideline_hash,
                    guideline_html,
                    guideline_source,
                    guideline_data,
                    3,
                ),
            )
            async with engine.connect() as connection:
                for (
                    part_id,
                    widget_id,
                    render_mode,
                    expected_hash,
                    expected_html,
                    expected_source,
                    expected_data,
                    expected_version,
                ) in expected_payloads:
                    message_part_row = (
                        await connection.execute(
                            text(
                                "SELECT rendered_html_cipher, source_spec_cipher, "
                                "data_cipher, widget_version, key_version "
                                "FROM message_part WHERE id = :id"
                            ),
                            {"id": part_id},
                        )
                    ).one()
                    assert (
                        cipher.decrypt(
                            message_part_row.rendered_html_cipher,
                            message_part_row.key_version,
                            part_id.bytes,
                        )
                        == expected_html
                    )
                    expected_source_text = (
                        expected_source
                        if isinstance(expected_source, str)
                        else json.dumps(
                            expected_source,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                    )
                    assert (
                        cipher.decrypt(
                            message_part_row.source_spec_cipher,
                            message_part_row.key_version,
                            part_id.bytes,
                        )
                        == expected_source_text
                    )
                    assert (
                        json.loads(
                            cipher.decrypt(
                                message_part_row.data_cipher,
                                message_part_row.key_version,
                                part_id.bytes,
                            )
                        )
                        == expected_data
                    )
                    assert message_part_row.widget_version == expected_version

                    widget_row = (
                        await connection.execute(
                            text(
                                "SELECT widget_id, template_hash, render_mode, "
                                "sanitized_html_cipher, source_cipher, "
                                "data_cipher, key_version "
                                "FROM widget_instance WHERE message_part_id = :id"
                            ),
                            {"id": part_id},
                        )
                    ).one()
                    assert widget_row.widget_id == widget_id
                    assert widget_row.template_hash == expected_hash
                    assert widget_row.render_mode == render_mode
                    assert (
                        cipher.decrypt(
                            widget_row.sanitized_html_cipher,
                            widget_row.key_version,
                            part_id.bytes,
                        )
                        == expected_html
                    )
                    assert (
                        cipher.decrypt(
                            widget_row.source_cipher,
                            widget_row.key_version,
                            part_id.bytes,
                        )
                        == expected_source_text
                    )
                    assert (
                        json.loads(
                            cipher.decrypt(
                                widget_row.data_cipher,
                                widget_row.key_version,
                                part_id.bytes,
                            )
                        )
                        == expected_data
                    )

            integrations = PostgresIntegrationStore(sessions, cipher)
            registry = await integrations.list_widgets(owner_id, integration_id)
            assert [widget.widget_id for widget in registry] == ["card", "guide"]
            card, guide = registry
            assert card.mode is WidgetMode.TEMPLATE
            assert card.template == "<p>{{ state }}</p>"
            assert card.guideline is None
            assert card.version == 2
            assert card.template_hash == template_hash
            assert card.params_schema == {}
            assert card.enabled is True
            assert "placement" not in card.model_dump(mode="json")
            assert guide.mode is WidgetMode.GUIDELINE
            assert guide.guideline == "Render a compact table."
            assert guide.template is None
            assert guide.version == 1
            assert guide.template_hash == guideline_hash
            assert guide.params_schema == {"type": "object"}
            assert "placement" not in guide.model_dump(mode="json")

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "b8e4f1a6c2d9")
                )
                await connection.commit()

            async with engine.begin() as connection:
                restored_defaults = {
                    row.table_name: row.column_default
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT table_name, column_default "
                                "FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND column_name = 'placement' "
                                "AND table_name IN "
                                "('widget_instance', 'widget_registry')"
                            )
                        )
                    ).all()
                }
                assert set(restored_defaults) == {
                    "widget_instance",
                    "widget_registry",
                }
                for default in restored_defaults.values():
                    assert default is not None
                    assert "inline" in default
                restored_constraints = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT conname FROM pg_constraint "
                                "WHERE conrelid IN ("
                                "'widget_instance'::regclass, "
                                "'widget_registry'::regclass)"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert {
                    "widget_instance_placement_check",
                    "widget_registry_placement_check",
                } <= restored_constraints
                instance_placements = (
                    (
                        await connection.execute(
                            text("SELECT placement FROM widget_instance")
                        )
                    )
                    .scalars()
                    .all()
                )
                assert set(instance_placements) == {"inline"}
                registry_placements = (
                    (
                        await connection.execute(
                            text("SELECT placement FROM widget_registry")
                        )
                    )
                    .scalars()
                    .all()
                )
                assert set(registry_placements) == {"inline"}
                for table_name in ("widget_instance", "widget_registry"):
                    savepoint = await connection.begin_nested()
                    try:
                        with pytest.raises(IntegrityError):
                            await connection.execute(
                                text(f"UPDATE {table_name} SET placement = 'sidebar'")
                            )
                    finally:
                        await savepoint.rollback()

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, REVERSIBLE_HEAD)
                )
                await connection.commit()

            async with engine.connect() as connection:
                replayed_columns = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT table_name || '.' || column_name "
                                "FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name IN "
                                "('widget_instance', 'widget_registry')"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            assert "widget_instance.placement" not in replayed_columns
            assert "widget_registry.placement" not in replayed_columns
            replayed = await chat.messages(owner_id, 0, 10)
            replayed_widgets = [
                part for part in replayed[0].parts if isinstance(part, WidgetPart)
            ]
            assert [part.widget_id for part in replayed_widgets] == ["card", "guide"]
            assert [part.html for part in replayed_widgets] == [
                template_html,
                guideline_html,
            ]
            assert [part.widget_version for part in replayed_widgets] == [2, 3]
            registry_after = await integrations.list_widgets(owner_id, integration_id)
            assert [widget.widget_id for widget in registry_after] == [
                "card",
                "guide",
            ]
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_mcp_schema_widget_migration_round_trips_and_drops_widget_flag(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        integration_id = uuid4()
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "e5b1d7f3a9c2")
                )
                await connection.commit()
            async with engine.begin() as connection:
                await connection.execute(
                    text("INSERT INTO owner (id) VALUES (:owner)"),
                    {"owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO integration "
                        "(id, owner_id, label, kind, endpoint, widget_enabled, "
                        "created_at, updated_at) "
                        "VALUES (:integration, :owner, 'monitoring', 'mcp_http', "
                        "'https://mcp.example.test/mcp', true, now(), now())"
                    ),
                    {"integration": integration_id, "owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO integration_tool "
                        "(integration_id, name, description, schema_hash, "
                        "effect, enabled) "
                        "VALUES (:integration, 'status', 'Read status', "
                        "'legacy-hash', 'server_read', true)"
                    ),
                    {"integration": integration_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO widget_registry "
                        "(integration_id, widget_id, version, mode, "
                        "template_or_guideline, template_hash, params_schema, "
                        "enabled) "
                        "VALUES (:integration, 'card', 1, 'template', "
                        "'<p>{{ state }}</p>', :hash, '{}'::jsonb, true)"
                    ),
                    {"integration": integration_id, "hash": "a" * 64},
                )

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, REVERSIBLE_HEAD)
                )
                await connection.commit()

            async with engine.connect() as connection:
                integration_columns = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'integration'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                tool_columns = {
                    row[0]: row[1]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT column_name, is_nullable "
                                "FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'integration_tool'"
                            )
                        )
                    ).all()
                }
                widget_columns = {
                    row[0]: row[1]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT column_name, is_nullable "
                                "FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'widget_registry'"
                            )
                        )
                    ).all()
                }
                constraints = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT conname FROM pg_constraint "
                                "WHERE conrelid = 'widget_registry'::regclass"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                tool_row = (
                    await connection.execute(
                        text(
                            "SELECT description, schema_hash, input_schema, "
                            "output_schema FROM integration_tool "
                            "WHERE integration_id = :integration "
                            "AND name = 'status'"
                        ),
                        {"integration": integration_id},
                    )
                ).one()
                widget_row = (
                    await connection.execute(
                        text(
                            "SELECT widget_id, origin, tool_name, "
                            "schema_fingerprint FROM widget_registry "
                            "WHERE integration_id = :integration "
                            "AND widget_id = 'card'"
                        ),
                        {"integration": integration_id},
                    )
                ).one()
            assert "widget_enabled" not in integration_columns
            assert tool_columns["input_schema"] == "YES"
            assert tool_columns["output_schema"] == "YES"
            assert widget_columns["tool_name"] == "YES"
            assert widget_columns["origin"] == "NO"
            assert widget_columns["schema_fingerprint"] == "NO"
            assert {
                "widget_registry_origin_check",
                "widget_registry_tool_name_check",
                "widget_registry_origin_tool_check",
                "widget_registry_integration_tool_key",
            } <= constraints
            assert tool_row[0] == "Read status"
            assert tool_row[1] == "legacy-hash"
            assert tool_row[2] is None
            assert tool_row[3] is None
            assert widget_row[0] == "card"
            assert widget_row[1] == "mcp"
            assert widget_row[2] is None
            assert widget_row[3] == ""

            async with engine.begin() as connection:
                await connection.execute(
                    text(
                        "INSERT INTO widget_registry "
                        "(integration_id, widget_id, version, mode, "
                        "template_or_guideline, template_hash, params_schema, "
                        "enabled, tool_name, origin, schema_fingerprint) "
                        "VALUES (:integration, 'tool.1', 1, 'template', "
                        "'<p>{{ state }}</p>', :hash, '{}'::jsonb, true, "
                        "'status', 'neutral', 'fp')"
                    ),
                    {"integration": integration_id, "hash": "b" * 64},
                )
            async with engine.begin() as connection:
                savepoint = await connection.begin_nested()
                try:
                    with pytest.raises(IntegrityError):
                        await connection.execute(
                            text(
                                "INSERT INTO widget_registry "
                                "(integration_id, widget_id, version, mode, "
                                "template_or_guideline, template_hash, "
                                "params_schema, enabled, tool_name, origin, "
                                "schema_fingerprint) "
                                "VALUES (:integration, 'tool.2', 1, 'template', "
                                "'<p>{{ state }}</p>', :hash, '{}'::jsonb, true, "
                                "'status', 'neutral', 'fp')"
                            ),
                            {"integration": integration_id, "hash": "c" * 64},
                        )
                finally:
                    await savepoint.rollback()
            async with engine.begin() as connection:
                savepoint = await connection.begin_nested()
                try:
                    with pytest.raises(IntegrityError):
                        await connection.execute(
                            text(
                                "INSERT INTO widget_registry "
                                "(integration_id, widget_id, version, mode, "
                                "template_or_guideline, template_hash, "
                                "params_schema, enabled, tool_name, origin, "
                                "schema_fingerprint) "
                                "VALUES (:integration, 'bad.1', 1, 'template', "
                                "'<p>x</p>', :hash, '{}'::jsonb, true, NULL, "
                                "'neutral', 'fp')"
                            ),
                            {"integration": integration_id, "hash": "d" * 64},
                        )
                finally:
                    await savepoint.rollback()

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "e5b1d7f3a9c2")
                )
                await connection.commit()
            async with engine.connect() as connection:
                downgraded_integration_columns = {
                    row[0]: row[1]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT column_name, is_nullable "
                                "FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'integration' "
                                "AND column_name = 'widget_enabled'"
                            )
                        )
                    ).all()
                }
                downgraded_tool_columns = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT column_name "
                                "FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'integration_tool'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                downgraded_widget_columns = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT column_name "
                                "FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'widget_registry'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                downgraded_constraints = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT conname FROM pg_constraint "
                                "WHERE conrelid = 'widget_registry'::regclass"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                flag = (
                    await connection.execute(
                        text(
                            "SELECT widget_enabled FROM integration "
                            "WHERE id = :integration"
                        ),
                        {"integration": integration_id},
                    )
                ).scalar_one()
                tool_count = (
                    await connection.execute(
                        text(
                            "SELECT count(*) FROM integration_tool "
                            "WHERE integration_id = :integration"
                        ),
                        {"integration": integration_id},
                    )
                ).scalar_one()
                widget_count = (
                    await connection.execute(
                        text(
                            "SELECT count(*) FROM widget_registry "
                            "WHERE integration_id = :integration"
                        ),
                        {"integration": integration_id},
                    )
                ).scalar_one()
            assert downgraded_integration_columns == {"widget_enabled": "NO"}
            assert "input_schema" not in downgraded_tool_columns
            assert "output_schema" not in downgraded_tool_columns
            assert not {"tool_name", "origin", "schema_fingerprint"} & (
                downgraded_widget_columns
            )
            assert (
                not {
                    "widget_registry_origin_check",
                    "widget_registry_tool_name_check",
                    "widget_registry_origin_tool_check",
                    "widget_registry_integration_tool_key",
                }
                & downgraded_constraints
            )
            assert flag is False
            assert tool_count == 1
            assert widget_count == 2
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_mcp_prompts_resources_migration_creates_and_drops_tables(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                # Stop at the MCP migration head: later auth migrations
                # (0047) drop auth_state irreversibly and refuse downgrade.
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "a7d4c2e9f1b6")
                )
                await connection.commit()
            async with engine.connect() as connection:
                tables = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT tablename FROM pg_tables "
                                "WHERE schemaname = 'public'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            assert {
                "integration_prompt",
                "integration_resource",
                "integration_resource_template",
            } <= tables
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "f2c8b6a4d9e1")
                )
                await connection.commit()
            async with engine.connect() as connection:
                downgraded = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT tablename FROM pg_tables "
                                "WHERE schemaname = 'public'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
            assert (
                not {
                    "integration_prompt",
                    "integration_resource",
                    "integration_resource_template",
                }
                & downgraded
            )
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_memory_encryption_migration_requires_cipher_for_legacy_rows(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "d9e3a5f7b2c4")
                )
                await connection.commit()
            async with engine.begin() as connection:
                owner_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO owner (id) VALUES (gen_random_uuid()) "
                            "RETURNING id"
                        )
                    )
                ).scalar_one()
                await connection.execute(
                    text(
                        "INSERT INTO memory ("
                        "id, owner_id, scope_kind, character_id, area, type, "
                        "layer, content, normalized_content, fact_kind, "
                        "confidence, importance, pinned, status, "
                        "current_revision_id, version"
                        ") VALUES ("
                        "gen_random_uuid(), :owner, 'owner_shared', NULL, "
                        "'personal', 'semantic', 'long_term', "
                        "'Legacy synthetic secret', 'legacy synthetic secret', "
                        "'explicit', 0.9, 0.5, false, 'active', "
                        "gen_random_uuid(), 1"
                        ")"
                    ),
                    {"owner": owner_id},
                )
            with pytest.raises(RuntimeError, match="encryption key"):
                await apply_migrations(postgres_dsn)
            assert await current_revision(postgres_dsn) == "d9e3a5f7b2c4"
            async with engine.connect() as connection:
                memory_columns = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'memory'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                plaintext = (
                    (await connection.execute(text("SELECT content FROM memory")))
                    .scalars()
                    .all()
                )
            assert "content_cipher" not in memory_columns
            assert "key_version" not in memory_columns
            assert "normalized_content_hash" not in memory_columns
            assert plaintext == ["Legacy synthetic secret"]
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_memory_encryption_migration_encrypts_legacy_rows_and_rolls_back(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        cipher = ChatCipher({1: token_bytes(32)}, active_version=1)
        owner_id = uuid4()
        active_id, deleted_id = uuid4(), uuid4()
        active_revision, deleted_revision = uuid4(), uuid4()
        active_content = "Legacy active secret"
        deleted_content = "Legacy deleted secret"

        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "d9e3a5f7b2c4")
                )
                await connection.commit()
            async with engine.begin() as connection:
                await connection.execute(
                    text("INSERT INTO owner (id) VALUES (:owner)"),
                    {"owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO memory ("
                        "id, owner_id, scope_kind, character_id, area, type, "
                        "layer, content, normalized_content, fact_kind, "
                        "confidence, importance, pinned, status, "
                        "current_revision_id, version"
                        ") VALUES ("
                        ":active, :owner, 'owner_shared', NULL, 'personal', "
                        "'semantic', 'long_term', :content, :normalized, "
                        "'explicit', 0.9, 0.5, false, 'active', :revision, 1"
                        "), ("
                        ":deleted, :owner, 'owner_shared', NULL, 'personal', "
                        "'semantic', 'long_term', :deleted_content, "
                        ":deleted_normalized, 'explicit', 0.9, 0.5, false, "
                        "'deleted', :deleted_revision, 2"
                        ")"
                    ),
                    {
                        "active": active_id,
                        "deleted": deleted_id,
                        "owner": owner_id,
                        "content": active_content,
                        "normalized": normalize_content(active_content),
                        "revision": active_revision,
                        "deleted_content": deleted_content,
                        "deleted_normalized": normalize_content(deleted_content),
                        "deleted_revision": deleted_revision,
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO memory_revision ("
                        "id, memory_id, parent_id, content, fact_kind, "
                        "confidence, valid_from, valid_to, reason, actor, "
                        "created_at"
                        ") VALUES ("
                        ":active_revision, :active, NULL, :active_content, "
                        "'explicit', 0.9, NULL, NULL, '', 'user', now()"
                        "), ("
                        ":deleted_revision, :deleted, NULL, :deleted_content, "
                        "'explicit', 0.9, NULL, NULL, '', 'user', now()"
                        ")"
                    ),
                    {
                        "active_revision": active_revision,
                        "active": active_id,
                        "active_content": active_content,
                        "deleted_revision": deleted_revision,
                        "deleted": deleted_id,
                        "deleted_content": deleted_content,
                    },
                )
            await _upgrade_database(postgres_dsn, REVERSIBLE_HEAD, cipher=cipher)

            async with engine.connect() as connection:
                memory_columns = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'memory'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                revision_columns = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'memory_revision'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert "content" not in memory_columns
                assert "normalized_content" not in memory_columns
                assert {
                    "content_cipher",
                    "key_version",
                    "normalized_content_hash",
                } <= memory_columns
                assert "content" not in revision_columns
                assert {"content_cipher", "key_version"} <= revision_columns

                active_row = (
                    await connection.execute(
                        text(
                            "SELECT status, content_cipher, key_version, "
                            "normalized_content_hash FROM memory WHERE id = :id"
                        ),
                        {"id": active_id},
                    )
                ).one()
                assert active_row.status == "active"
                assert active_row.key_version == 1
                assert active_row.content_cipher is not None
                active_ciphertext = bytes(active_row.content_cipher)
                assert active_content.encode() not in active_ciphertext
                assert (
                    active_row.normalized_content_hash
                    == hashlib.sha256(
                        normalize_content(active_content).encode("utf-8")
                    ).hexdigest()
                )
                assert (
                    cipher.decrypt(
                        active_ciphertext,
                        active_row.key_version,
                        memory_aad("memory", owner_id, active_id),
                    )
                    == active_content
                )

                deleted_row = (
                    await connection.execute(
                        text(
                            "SELECT status, content_cipher, key_version, "
                            "normalized_content_hash FROM memory WHERE id = :id"
                        ),
                        {"id": deleted_id},
                    )
                ).one()
                assert deleted_row.status == "deleted"
                assert deleted_row.content_cipher is None
                assert deleted_row.key_version is None
                assert (
                    deleted_row.normalized_content_hash
                    == hashlib.sha256(
                        normalize_content(deleted_content).encode("utf-8")
                    ).hexdigest()
                )

                revision_row = (
                    await connection.execute(
                        text(
                            "SELECT content_cipher, key_version FROM memory_revision "
                            "WHERE id = :id"
                        ),
                        {"id": active_revision},
                    )
                ).one()
                assert revision_row.key_version == 1
                assert revision_row.content_cipher is not None
                revision_ciphertext = bytes(revision_row.content_cipher)
                assert active_content.encode() not in revision_ciphertext
                assert (
                    cipher.decrypt(
                        revision_ciphertext,
                        revision_row.key_version,
                        memory_aad(
                            "memory_revision",
                            owner_id,
                            active_revision,
                            memory_id=active_id,
                        ),
                    )
                    == active_content
                )
                deleted_revision_count = (
                    await connection.execute(
                        text(
                            "SELECT count(*) FROM memory_revision WHERE memory_id = :id"
                        ),
                        {"id": deleted_id},
                    )
                ).scalar_one()
                assert deleted_revision_count == 0

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "d9e3a5f7b2c4", cipher=cipher)
                )
                await connection.commit()

            async with engine.connect() as connection:
                memory_columns = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'memory'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                revision_columns = set(
                    (
                        await connection.execute(
                            text(
                                "SELECT column_name FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'memory_revision'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert {"content", "normalized_content"} <= memory_columns
                assert (
                    not {
                        "content_cipher",
                        "key_version",
                        "normalized_content_hash",
                    }
                    & memory_columns
                )
                assert "content" in revision_columns
                assert not {"content_cipher", "key_version"} & revision_columns

                active_row = (
                    await connection.execute(
                        text(
                            "SELECT content, normalized_content FROM memory "
                            "WHERE id = :id"
                        ),
                        {"id": active_id},
                    )
                ).one()
                assert active_row.content == active_content
                assert active_row.normalized_content == normalize_content(
                    active_content
                )
                deleted_row = (
                    await connection.execute(
                        text(
                            "SELECT content, normalized_content FROM memory "
                            "WHERE id = :id"
                        ),
                        {"id": deleted_id},
                    )
                ).one()
                assert deleted_row.content == "(deleted)"
                assert deleted_row.normalized_content == normalize_content("(deleted)")
                revision_row = (
                    await connection.execute(
                        text("SELECT content FROM memory_revision WHERE id = :id"),
                        {"id": active_revision},
                    )
                ).one()
                assert revision_row.content == active_content
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_chat_submission_backfill_migration_backfills_legacy_chat_jobs(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        persona_id = uuid4()
        first_conversation = uuid4()
        second_conversation = uuid4()
        first_turn = uuid4()
        second_turn = uuid4()
        duplicate_turn = uuid4()
        first_key = uuid4()
        second_key = uuid4()
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "d4a1e7c9b2f3")
                )
                await connection.commit()
            async with engine.begin() as connection:
                await connection.execute(
                    text("INSERT INTO owner (id) VALUES (:owner)"),
                    {"owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO persona (id, owner_id, name, core_version) "
                        "VALUES (:persona, :owner, 'Main', 1)"
                    ),
                    {"persona": persona_id, "owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO conversation "
                        "(id, owner_id, persona_id, active) VALUES "
                        "(:first, :owner, :persona, true), "
                        "(:second, :owner, :persona, false)"
                    ),
                    {
                        "first": first_conversation,
                        "second": second_conversation,
                        "owner": owner_id,
                        "persona": persona_id,
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO chat_job "
                        "(id, conversation_id, input_sequence, idempotency_key, "
                        "trace_id, state, created_at) VALUES "
                        "(:first_turn, :first_conversation, 1, :first_key, "
                        ":trace, 'succeeded', '2026-01-01T00:00:00Z'), "
                        "(:second_turn, :second_conversation, 1, :second_key, "
                        ":trace, 'succeeded', '2026-01-02T00:00:00Z'), "
                        "(:duplicate_turn, :second_conversation, 2, :first_key, "
                        ":trace, 'succeeded', '2026-01-03T00:00:00Z')"
                    ),
                    {
                        "first_turn": first_turn,
                        "second_turn": second_turn,
                        "duplicate_turn": duplicate_turn,
                        "first_conversation": first_conversation,
                        "second_conversation": second_conversation,
                        "first_key": first_key,
                        "second_key": second_key,
                        "trace": uuid4(),
                    },
                )
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "e5b1d7f3a9c2")
                )
                await connection.commit()
            async with engine.connect() as connection:
                rows = {
                    row.idempotency_key: row
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT idempotency_key, conversation_id, turn_id, "
                                "request_hash FROM chat_submission "
                                "WHERE owner_id = :owner"
                            ),
                            {"owner": owner_id},
                        )
                    ).all()
                }
            assert set(rows) == {first_key, second_key}
            assert rows[first_key].conversation_id == first_conversation
            assert rows[first_key].turn_id == first_turn
            assert bytes(rows[first_key].request_hash) == b""
            assert rows[second_key].conversation_id == second_conversation
            assert rows[second_key].turn_id == second_turn
            assert bytes(rows[second_key].request_hash) == b""
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, REVERSIBLE_HEAD)
                )
                await connection.commit()
            async with engine.connect() as connection:
                count = (
                    await connection.execute(
                        text(
                            "SELECT count(*) FROM chat_submission "
                            "WHERE owner_id = :owner"
                        ),
                        {"owner": owner_id},
                    )
                ).scalar_one()
            assert count == 2
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_chat_submission_backfill_migration_preserves_receipts_and_downgrades(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        owner_id = uuid4()
        persona_id = uuid4()
        conversation_id = uuid4()
        legacy_turn = uuid4()
        existing_turn = uuid4()
        tombstone_turn = uuid4()
        legacy_key = uuid4()
        existing_key = uuid4()
        tombstone_key = uuid4()
        existing_hash = b"r" * 32
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "c4e8b2a6f1d3")
                )
                await connection.commit()
            async with engine.begin() as connection:
                await connection.execute(
                    text("INSERT INTO owner (id) VALUES (:owner)"),
                    {"owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO persona (id, owner_id, name, core_version) "
                        "VALUES (:persona, :owner, 'Main', 1)"
                    ),
                    {"persona": persona_id, "owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO conversation "
                        "(id, owner_id, persona_id, active) "
                        "VALUES (:conversation, :owner, :persona, true)"
                    ),
                    {
                        "conversation": conversation_id,
                        "owner": owner_id,
                        "persona": persona_id,
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO chat_job "
                        "(id, conversation_id, input_sequence, idempotency_key, "
                        "trace_id, state) VALUES "
                        "(:legacy_turn, :conversation, 1, :legacy_key, :trace, "
                        "'succeeded'), "
                        "(:existing_turn, :conversation, 2, :existing_key, :trace, "
                        "'succeeded'), "
                        "(:tombstone_turn, :conversation, 3, :tombstone_key, :trace, "
                        "'succeeded')"
                    ),
                    {
                        "legacy_turn": legacy_turn,
                        "existing_turn": existing_turn,
                        "tombstone_turn": tombstone_turn,
                        "conversation": conversation_id,
                        "legacy_key": legacy_key,
                        "existing_key": existing_key,
                        "tombstone_key": tombstone_key,
                        "trace": uuid4(),
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO chat_submission "
                        "(owner_id, idempotency_key, conversation_id, turn_id, "
                        "request_hash) VALUES "
                        "(:owner, :existing_key, :conversation, :existing_turn, "
                        ":existing_hash), "
                        "(:owner, :tombstone_key, NULL, NULL, ''::bytea)"
                    ),
                    {
                        "owner": owner_id,
                        "existing_key": existing_key,
                        "conversation": conversation_id,
                        "existing_turn": existing_turn,
                        "existing_hash": existing_hash,
                        "tombstone_key": tombstone_key,
                    },
                )
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, REVERSIBLE_HEAD)
                )
                await connection.commit()
            async with engine.connect() as connection:
                rows = {
                    row.idempotency_key: row
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT idempotency_key, conversation_id, turn_id, "
                                "request_hash FROM chat_submission "
                                "WHERE owner_id = :owner"
                            ),
                            {"owner": owner_id},
                        )
                    ).all()
                }
            assert set(rows) == {legacy_key, existing_key, tombstone_key}
            assert rows[legacy_key].conversation_id == conversation_id
            assert rows[legacy_key].turn_id == legacy_turn
            assert bytes(rows[legacy_key].request_hash) == b""
            assert rows[existing_key].conversation_id == conversation_id
            assert rows[existing_key].turn_id == existing_turn
            assert bytes(rows[existing_key].request_hash) == existing_hash
            assert rows[tombstone_key].conversation_id is None
            assert rows[tombstone_key].turn_id is None
            assert bytes(rows[tombstone_key].request_hash) == b""
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "c4e8b2a6f1d3")
                )
                await connection.commit()
            async with engine.connect() as connection:
                rows = {
                    row.idempotency_key: row
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT idempotency_key, conversation_id, turn_id, "
                                "request_hash FROM chat_submission "
                                "WHERE owner_id = :owner"
                            ),
                            {"owner": owner_id},
                        )
                    ).all()
                }
            assert set(rows) == {existing_key, tombstone_key}
            assert rows[tombstone_key].turn_id is None
            assert bytes(rows[existing_key].request_hash) == existing_hash
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_integration_tool_effect_default_matches_model_and_migrates(
    postgres_dsn: str,
) -> None:
    model_default = IntegrationTool.model_fields["effect"].default
    assert model_default is Effect.SERVER_WRITE
    schema_default = metadata.tables["integration_tool"].c.effect.server_default
    assert schema_default is not None
    assert "server_write" in str(schema_default.arg)

    async def exercise() -> None:
        owner_id = uuid4()
        integration_id = uuid4()
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "c4e8b2a6f1d3")
                )
                await connection.commit()
            async with engine.begin() as connection:
                await connection.execute(
                    text("INSERT INTO owner (id) VALUES (:owner)"),
                    {"owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO integration "
                        "(id, owner_id, label, kind, endpoint, created_at, "
                        "updated_at) VALUES (:integration, :owner, 'legacy', "
                        "'mcp_http', 'https://mcp.example.test/mcp', now(), now())"
                    ),
                    {"integration": integration_id, "owner": owner_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO integration_tool "
                        "(integration_id, name, effect) VALUES "
                        "(:integration, 'legacy_read', 'server_read')"
                    ),
                    {"integration": integration_id},
                )
                await connection.execute(
                    text(
                        "INSERT INTO integration_tool (integration_id, name) "
                        "VALUES (:integration, 'default_row')"
                    ),
                    {"integration": integration_id},
                )
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, REVERSIBLE_HEAD)
                )
                await connection.commit()
            async with engine.begin() as connection:
                column_default = (
                    await connection.execute(
                        text(
                            "SELECT column_default FROM information_schema.columns "
                            "WHERE table_schema = 'public' "
                            "AND table_name = 'integration_tool' "
                            "AND column_name = 'effect'"
                        )
                    )
                ).scalar_one()
                await connection.execute(
                    text(
                        "INSERT INTO integration_tool (integration_id, name) "
                        "VALUES (:integration, 'new_row')"
                    ),
                    {"integration": integration_id},
                )
                effects = {
                    row.name: row.effect
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT name, effect FROM integration_tool "
                                "WHERE integration_id = :integration"
                            ),
                            {"integration": integration_id},
                        )
                    ).all()
                }
            assert "server_write" in column_default
            assert "server_read" not in column_default
            assert effects == {
                "legacy_read": "server_read",
                "default_row": "server_read",
                "new_row": "server_write",
            }
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "c4e8b2a6f1d3")
                )
                await connection.commit()
            async with engine.begin() as connection:
                downgraded_default = (
                    await connection.execute(
                        text(
                            "SELECT column_default FROM information_schema.columns "
                            "WHERE table_schema = 'public' "
                            "AND table_name = 'integration_tool' "
                            "AND column_name = 'effect'"
                        )
                    )
                ).scalar_one()
                await connection.execute(
                    text(
                        "INSERT INTO integration_tool (integration_id, name) "
                        "VALUES (:integration, 'downgraded_row')"
                    ),
                    {"integration": integration_id},
                )
                downgraded_effect = (
                    await connection.execute(
                        text(
                            "SELECT effect FROM integration_tool "
                            "WHERE integration_id = :integration "
                            "AND name = 'downgraded_row'"
                        ),
                        {"integration": integration_id},
                    )
                ).scalar_one()
            assert "server_read" in downgraded_default
            assert "server_write" not in downgraded_default
            assert downgraded_effect == "server_read"
        finally:
            await engine.dispose()

    asyncio.run(exercise())


def test_data_model_matches_schema_and_migration_defaults() -> None:
    from pathlib import Path

    text_doc = (
        Path(__file__).resolve().parents[1] / "docs" / "DATA_MODEL.md"
    ).read_text(encoding="utf-8")
    lines = {
        line.split("|", 2)[1].strip(): line
        for line in text_doc.splitlines()
        if line.startswith("| ")
    }
    memory_line = lines["memory"]
    memory_revision_line = lines["memory_revision"]
    chat_outbox_line = lines["chat_outbox"]
    integration_tool_line = lines["integration_tool"]

    assert "content_cipher" in memory_line
    assert "key_version" in memory_line
    assert "normalized_content_hash" in memory_line
    assert "(status = 'deleted') = (content_cipher IS NULL)" in memory_line
    assert "content_cipher" in memory_revision_line
    assert "key_version" in memory_revision_line
    assert "stream_id" in chat_outbox_line
    assert "seq" in chat_outbox_line
    assert "index(stream_id, seq)" in chat_outbox_line
    assert "server_write" in integration_tool_line
    assert "server_read" in integration_tool_line

    memory = metadata.tables["memory"]
    assert {"content_cipher", "key_version", "normalized_content_hash"} <= set(
        memory.c.keys()
    )
    assert "content" not in memory.c
    assert "normalized_content" not in memory.c
    assert "key_version" in metadata.tables["memory_revision"].c
    outbox_indexes = {
        index.name: [column.name for column in index.columns]
        for index in metadata.tables["chat_outbox"].indexes
    }
    assert outbox_indexes["chat_outbox_stream_seq"] == ["stream_id", "seq"]


def test_character_voice_style_description_migration_round_trip_and_constraints(
    postgres_dsn: str,
) -> None:
    async def exercise() -> None:
        engine = create_engine(postgres_dsn)
        try:
            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _upgrade_to(sync, "b6e2f4a8c1d3")
                )
                await connection.commit()
            async with engine.begin() as connection:
                owner_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO owner (id) VALUES (gen_random_uuid()) "
                            "RETURNING id"
                        )
                    )
                ).scalar_one()
                persona_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO persona (id, owner_id, name, core_version) "
                            "VALUES (gen_random_uuid(), :owner, 'Main', 1) RETURNING id"
                        ),
                        {"owner": owner_id},
                    )
                ).scalar_one()
                legacy_character_id = (
                    await connection.execute(
                        text(
                            "INSERT INTO character_bundle "
                            "(id, owner_id, persona_id, name, model_id, rig_path) "
                            "VALUES (gen_random_uuid(), :owner, :persona, 'Legacy', "
                            "'iruka', '/models/iruka/rig.json') RETURNING id"
                        ),
                        {"owner": owner_id, "persona": persona_id},
                    )
                ).scalar_one()

            async with engine.connect() as connection:
                await connection.run_sync(lambda sync: _upgrade_to(sync, "head"))
                await connection.commit()

            async with engine.begin() as connection:
                legacy = (
                    await connection.execute(
                        text(
                            "SELECT voice_style_description FROM character_bundle "
                            "WHERE id = :character"
                        ),
                        {"character": legacy_character_id},
                    )
                ).one()
                assert legacy.voice_style_description is None

                async def insert_bundle(
                    description: str | None,
                    *,
                    provider_id: UUID | None = None,
                ) -> None:
                    new_persona = uuid4()
                    await connection.execute(
                        text(
                            "INSERT INTO persona (id, owner_id, name, core_version) "
                            "VALUES (:persona, :owner, 'Synthetic', 1)"
                        ),
                        {"persona": new_persona, "owner": owner_id},
                    )
                    await connection.execute(
                        text(
                            "INSERT INTO character_bundle "
                            "(id, owner_id, persona_id, name, model_id, rig_path, "
                            "provider_id, voice_style_description) VALUES "
                            "(gen_random_uuid(), :owner, :persona, 'Synthetic', "
                            "'iruka', '/models/iruka/rig.json', :provider, "
                            ":description)"
                        ),
                        {
                            "owner": owner_id,
                            "persona": new_persona,
                            "provider": provider_id,
                            "description": description,
                        },
                    )

                async def reject_bundle(description: str | None) -> None:
                    savepoint = await connection.begin_nested()
                    try:
                        with pytest.raises(IntegrityError):
                            await insert_bundle(description)
                    finally:
                        await savepoint.rollback()

                constraints = {
                    row[0]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT conname FROM pg_constraint "
                                "WHERE conrelid = 'character_bundle'::regclass"
                            )
                        )
                    ).all()
                }
                assert "character_bundle_voice_style_description_check" in constraints
                assert (
                    "character_bundle_voice_style_description_bounds" not in constraints
                )

                # The description is independent of the TTS provider binding.
                await insert_bundle(None)
                await insert_bundle("A calm, mature voice with a low timbre.")
                await insert_bundle("a" * 2000)

                await reject_bundle("")
                await reject_bundle("   ")
                await reject_bundle("a" * 2001)
                await reject_bundle(" " + "a" * 2000)
                await reject_bundle("  padded but valid  ")
                await reject_bundle("A calm, mature voice with a low timbre.\n")
                await reject_bundle("A calm, mature voice with a low timbre.\t")

                await connection.execute(
                    text(
                        "UPDATE character_bundle SET voice_style_description = "
                        ":description WHERE id = :character"
                    ),
                    {
                        "description": "A soft, clear voice.",
                        "character": legacy_character_id,
                    },
                )
                updated = (
                    await connection.execute(
                        text(
                            "SELECT voice_style_description FROM character_bundle "
                            "WHERE id = :character"
                        ),
                        {"character": legacy_character_id},
                    )
                ).one()
                assert updated.voice_style_description == "A soft, clear voice."

            async with engine.connect() as connection:
                await connection.run_sync(
                    lambda sync: _downgrade_to(sync, "b6e2f4a8c1d3")
                )
                await connection.commit()

            async with engine.connect() as connection:
                columns = {
                    row[0]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT column_name "
                                "FROM information_schema.columns "
                                "WHERE table_schema = 'public' "
                                "AND table_name = 'character_bundle'"
                            )
                        )
                    ).all()
                }
                assert "voice_style_description" not in columns
                constraints = {
                    row[0]
                    for row in (
                        await connection.execute(
                            text(
                                "SELECT conname FROM pg_constraint "
                                "WHERE conrelid = 'character_bundle'::regclass"
                            )
                        )
                    ).all()
                }
                assert (
                    "character_bundle_voice_style_description_check" not in constraints
                )
                assert (
                    "character_bundle_voice_style_description_bounds" not in constraints
                )
                preserved = (
                    await connection.execute(
                        text("SELECT count(*) FROM character_bundle")
                    )
                ).scalar_one()
                assert int(preserved) >= 1
        finally:
            await engine.dispose()

    asyncio.run(exercise())
