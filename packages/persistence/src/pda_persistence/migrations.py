import re
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import asyncpg

_MIGRATION_LOCK_KEY = 8162293
_MIGRATION_NAME = re.compile(r"^(\d+)_[a-z0-9_]+\.sql$")


class MigrationError(RuntimeError):
    """The primary database schema cannot be migrated safely."""


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    path: Path


def discover_migrations(directory: Path) -> list[Migration]:
    if not directory.is_dir():
        raise MigrationError(f"Migration directory does not exist: {directory}")
    migrations: list[Migration] = []
    seen: set[int] = set()
    for path in sorted(directory.glob("*.sql")):
        match = _MIGRATION_NAME.match(path.name)
        if match is None:
            raise MigrationError(f"Invalid migration filename: {path.name}")
        version = int(match.group(1))
        if version <= 0 or version in seen:
            raise MigrationError(f"Duplicate or invalid migration version: {path.name}")
        seen.add(version)
        migrations.append(Migration(version=version, path=path))
    migrations.sort(key=lambda item: item.version)
    expected = list(range(1, len(migrations) + 1))
    if not migrations or [item.version for item in migrations] != expected:
        raise MigrationError(
            "Migration versions must form a contiguous sequence from 1"
        )
    return migrations


def plan_migrations(
    applied: Sequence[int], available: Sequence[Migration]
) -> list[Migration]:
    applied_list = list(applied)
    available_versions = [item.version for item in available]
    if (
        len(applied_list) > len(available_versions)
        or applied_list != available_versions[: len(applied_list)]
    ):
        raise MigrationError(
            f"Database schema versions {applied_list} are incompatible with {available_versions}"
        )
    return list(available[len(applied_list) :])


async def apply_migrations(dsn: str, directory: Path) -> list[int]:
    available = discover_migrations(directory)
    connection = await asyncpg.connect(dsn, timeout=3, command_timeout=30)
    try:
        await connection.execute("SELECT pg_advisory_lock($1)", _MIGRATION_LOCK_KEY)
        try:
            exists = await connection.fetchval(
                "SELECT to_regclass('public.schema_version')"
            )
            applied = (
                []
                if exists is None
                else [
                    row["version"]
                    for row in await connection.fetch(
                        "SELECT version FROM schema_version ORDER BY version"
                    )
                ]
            )
            pending = plan_migrations(applied, available)
            for migration in pending:
                await connection.execute(migration.path.read_text(encoding="utf-8"))
            final = [
                row["version"]
                for row in await connection.fetch(
                    "SELECT version FROM schema_version ORDER BY version"
                )
            ]
            if final != [item.version for item in available]:
                raise MigrationError("Schema version check failed after migration")
            return [item.version for item in pending]
        except BaseException:
            with suppress(asyncpg.PostgresError):
                await connection.execute("ROLLBACK")
            raise
        finally:
            with suppress(asyncpg.PostgresError):
                await connection.execute(
                    "SELECT pg_advisory_unlock($1)", _MIGRATION_LOCK_KEY
                )
    finally:
        await connection.close()
