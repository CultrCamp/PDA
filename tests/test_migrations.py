from pathlib import Path

import asyncpg
import pytest

from pda_persistence.migrations import (
    Migration,
    MigrationError,
    _is_ignorable_error,
    _is_transaction_control,
    _split_statements,
    discover_migrations,
    plan_migrations,
)


def test_discover_migrations_orders_repository_sql_files() -> None:
    migrations = discover_migrations(Path("migrations"))

    assert [migration.version for migration in migrations] == [
        1,
        2,
        3,
        4,
        5,
        6,
        7,
        8,
        9,
        10,
        11,
        12,
        13,
        14,
        15,
        16,
        17,
        18,
        19,
    ]
    assert [migration.path.name for migration in migrations] == [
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
    ]


def test_discover_migrations_rejects_gaps_and_duplicates(tmp_path: Path) -> None:
    (tmp_path / "0001_init.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "0003_gap.sql").write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(MigrationError):
        discover_migrations(tmp_path)

    (tmp_path / "0003_gap.sql").unlink()
    (tmp_path / "0001_duplicate.sql").write_text("SELECT 1;", encoding="utf-8")
    with pytest.raises(MigrationError):
        discover_migrations(tmp_path)


def test_plan_migrations_supports_fresh_forward_upgrade_and_noop() -> None:
    available = [
        Migration(1, Path("migrations/0001_base.sql")),
        Migration(2, Path("migrations/0002_providers.sql")),
    ]

    assert [m.version for m in plan_migrations([], available)] == [1, 2]
    assert [m.version for m in plan_migrations([1], available)] == [2]
    assert plan_migrations([1, 2], available) == []


@pytest.mark.parametrize("applied", [[2], [1, 3], [1, 2, 3]])
def test_plan_migrations_rejects_unknown_or_gapped_schema(applied: list[int]) -> None:
    available = [
        Migration(1, Path("migrations/0001_base.sql")),
        Migration(2, Path("migrations/0002_providers.sql")),
    ]

    with pytest.raises(MigrationError):
        plan_migrations(applied, available)


def test_split_statements_respects_quotes_comments_and_dollar_quotes() -> None:
    sql = (
        "BEGIN;\n"
        "-- comment; with semicolon\n"
        "SELECT 'a;b', \"c;d\";\n"
        "/* block; comment */\n"
        "CREATE FUNCTION f() RETURNS int LANGUAGE sql AS $$ SELECT 1; $$;\n"
        "COMMIT;"
    )

    assert _split_statements(sql) == [
        "BEGIN",
        "-- comment; with semicolon\nSELECT 'a;b', \"c;d\"",
        "/* block; comment */\nCREATE FUNCTION f() RETURNS int LANGUAGE sql AS $$ SELECT 1; $$",
        "COMMIT",
    ]
    assert _is_transaction_control("BEGIN")
    assert _is_transaction_control("  commit ")
    assert not _is_transaction_control("BEGIN WORK SELECT 1")


@pytest.mark.parametrize(
    "error",
    [
        asyncpg.DuplicateTableError('relation "owner" already exists'),
        asyncpg.UndefinedTableError('relation "owner" does not exist'),
        asyncpg.PostgresError("column not exists"),
    ],
)
def test_is_ignorable_error_treats_already_and_not_exists_as_warnings(
    error: asyncpg.PostgresError,
) -> None:
    assert _is_ignorable_error(error)


@pytest.mark.parametrize(
    "error",
    [
        asyncpg.DatatypeMismatchError(
            'column "version" is of type integer but expression is of type text'
        ),
        asyncpg.PostgresError("column type mismatch"),
        asyncpg.PostgresError("cannot cast automatically to type integer"),
    ],
)
def test_is_ignorable_error_keeps_type_mismatch_as_error(
    error: asyncpg.PostgresError,
) -> None:
    assert not _is_ignorable_error(error)
