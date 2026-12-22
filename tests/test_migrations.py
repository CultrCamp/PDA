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
