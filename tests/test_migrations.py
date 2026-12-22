from pathlib import Path

import pytest

from pda_persistence.migrations import (
    Migration,
    MigrationError,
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
    ]
    assert [migration.path.name for migration in migrations] == [
        "0001_chat.sql",
        "0002_worker_heartbeat.sql",
        "0003_auth.sql",
        "0004_auth_audit_context.sql",
        "0005_tool_policy.sql",
        "0006_providers.sql",
        "0007_provider_capabilities.sql",
        "0008_provider_speech_options.sql",
        "0009_provider_speech_optional_voice.sql",
        "0010_provider_capability_speech_options.sql",
        "0011_character_bundles.sql",
        "0012_character_registration.sql",
        "0013_personality_base_prompt.sql",
        "0014_provider_adapter_typecast.sql",
        "0015_emotion.sql",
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
        Migration(1, Path("migrations/0001_chat.sql")),
        Migration(2, Path("migrations/0002_worker_heartbeat.sql")),
    ]

    assert [m.version for m in plan_migrations([], available)] == [1, 2]
    assert [m.version for m in plan_migrations([1], available)] == [2]
    assert plan_migrations([1, 2], available) == []


@pytest.mark.parametrize("applied", [[2], [1, 3], [1, 2, 3]])
def test_plan_migrations_rejects_unknown_or_gapped_schema(applied: list[int]) -> None:
    available = [
        Migration(1, Path("migrations/0001_chat.sql")),
        Migration(2, Path("migrations/0002_worker_heartbeat.sql")),
    ]

    with pytest.raises(MigrationError):
        plan_migrations(applied, available)
