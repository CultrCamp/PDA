import logging
import re
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path

import asyncpg

_MIGRATION_LOCK_KEY = 8162293
_MIGRATION_NAME = re.compile(r"^(\d+)_[a-z0-9_]+\.sql$")
_DOLLAR_QUOTE = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$")
_TRANSACTION_CONTROL = frozenset(
    {"BEGIN", "COMMIT", "END", "START TRANSACTION", "ROLLBACK"}
)
_TYPE_MISMATCH_SQLSTATES = frozenset({"42804", "42846"})
_IGNORABLE_ERROR_MARKERS = ("already exists", "does not exist", "not exists")

logger = logging.getLogger(__name__)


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


def _split_statements(sql: str) -> list[str]:
    statements: list[str] = []
    buffer: list[str] = []
    index = 0
    length = len(sql)
    while index < length:
        char = sql[index]
        if char == "'":
            end = index + 1
            while end < length:
                if sql[end] == "'":
                    if end + 1 < length and sql[end + 1] == "'":
                        end += 2
                        continue
                    end += 1
                    break
                end += 1
            buffer.append(sql[index:end])
            index = end
        elif char == '"':
            end = index + 1
            while end < length:
                if sql[end] == '"':
                    if end + 1 < length and sql[end + 1] == '"':
                        end += 2
                        continue
                    end += 1
                    break
                end += 1
            buffer.append(sql[index:end])
            index = end
        elif sql.startswith("--", index):
            end = sql.find("\n", index)
            end = length if end == -1 else end
            buffer.append(sql[index:end])
            index = end
        elif sql.startswith("/*", index):
            end = sql.find("*/", index + 2)
            end = length if end == -1 else end + 2
            buffer.append(sql[index:end])
            index = end
        elif char == "$":
            match = _DOLLAR_QUOTE.match(sql, index)
            if match is None:
                buffer.append(char)
                index += 1
                continue
            tag = match.group(0)
            end = sql.find(tag, match.end())
            end = length if end == -1 else end + len(tag)
            buffer.append(sql[index:end])
            index = end
        elif char == ";":
            statement = "".join(buffer).strip()
            if statement:
                statements.append(statement)
            buffer = []
            index += 1
        else:
            buffer.append(char)
            index += 1
    trailing = "".join(buffer).strip()
    if trailing:
        statements.append(trailing)
    return statements


def _strip_comments(statement: str) -> str:
    without_block = re.sub(r"/\*.*?\*/", " ", statement, flags=re.DOTALL)
    without_line = re.sub(r"--[^\n]*", " ", without_block)
    return " ".join(without_line.split())


def _is_transaction_control(statement: str) -> bool:
    return _strip_comments(statement).upper() in _TRANSACTION_CONTROL


def _is_ignorable_error(error: asyncpg.PostgresError) -> bool:
    message = str(error).lower()
    if getattr(error, "sqlstate", None) in _TYPE_MISMATCH_SQLSTATES:
        return False
    if (
        "mismatch" in message
        or "is of type" in message
        or "cannot be cast" in message
    ):
        return False
    return any(marker in message for marker in _IGNORABLE_ERROR_MARKERS)


async def _apply_migration(
    connection: asyncpg.Connection, migration: Migration
) -> None:
    statements = [
        statement
        for statement in _split_statements(
            migration.path.read_text(encoding="utf-8")
        )
        if not _is_transaction_control(statement)
    ]
    async with connection.transaction():
        for statement in statements:
            try:
                async with connection.transaction():
                    await connection.execute(statement)
            except asyncpg.PostgresError as error:
                if not _is_ignorable_error(error):
                    raise
                logger.warning(
                    "migration_statement_ignored migration=%s sqlstate=%s error=%s",
                    migration.version,
                    getattr(error, "sqlstate", None),
                    error,
                )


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
                await _apply_migration(connection, migration)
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
