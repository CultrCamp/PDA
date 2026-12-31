"""Async Alembic upgrade path shared by startup, tooling and tests (ADR-023)."""

from __future__ import annotations

import logging
import re
from collections.abc import Generator
from contextlib import contextmanager, suppress
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import MetaData, Table, inspect, select, text
from sqlalchemy.exc import SQLAlchemyError

from pda_logging.redaction import classify_exception
from pda_persistence.db import create_null_pool_engine
from pda_persistence.settings import ChatCipher

_MIGRATION_LOCK_KEY = 8162293
_LEGACY_DOC_VERSION = re.compile(r"^(\d+)_")
_TYPE_MISMATCH_SQLSTATES = frozenset({"42804", "42846"})
_IGNORABLE_ERROR_MARKERS = ("already exists", "does not exist", "not exists")
logger = logging.getLogger(__name__)


class MigrationError(RuntimeError):
    """The primary database schema cannot be migrated safely."""


def migration_directory() -> Path:
    candidate = Path("/app/migrations")
    if candidate.is_dir():
        return candidate
    return Path(__file__).resolve().parents[4] / "migrations"


def migration_config(directory: Path | None = None) -> Config:
    path = directory or migration_directory()
    cfg = Config()
    cfg.set_main_option("script_location", str(path))
    cfg.set_main_option("version_table", "alembic_version")
    cfg.set_main_option("sqlalchemy.url", "postgresql+asyncpg://placeholder")
    return cfg


def head_revision(directory: Path | None = None) -> str:
    heads = ScriptDirectory.from_config(migration_config(directory)).get_heads()
    if len(heads) != 1:
        raise MigrationError(f"Expected a single Alembic head, found {heads}")
    return heads[0]


def _read_revision(sync_connection) -> str | None:
    context = MigrationContext.configure(sync_connection)
    return context.get_current_revision()


def _sqlstate(error: BaseException) -> str | None:
    orig = getattr(error, "orig", error)
    for attr in ("sqlstate", "pgcode"):
        value = getattr(orig, attr, None)
        if value:
            return str(value)
    return None


def _is_ignorable_migration_error(error: BaseException) -> bool:
    """Match the previous runner's quiet handling of existing/missing objects."""
    message = str(error).lower()
    if _sqlstate(error) in _TYPE_MISMATCH_SQLSTATES:
        return False
    if "mismatch" in message or "is of type" in message or "cannot be cast" in message:
        return False
    return any(marker in message for marker in _IGNORABLE_ERROR_MARKERS)


@contextmanager
def _quiet_statements(sync_connection) -> Generator[None]:
    """Run each Alembic statement in a savepoint and warn on ignorable errors."""
    original_execute = sync_connection.execute
    depth = 0

    def execute(statement, *args, **kwargs):
        nonlocal depth
        if depth:
            return original_execute(statement, *args, **kwargs)
        depth += 1
        nested = sync_connection.begin_nested()
        try:
            result = original_execute(statement, *args, **kwargs)
        except BaseException as error:
            nested.rollback()
            if isinstance(error, SQLAlchemyError) and _is_ignorable_migration_error(
                error
            ):
                exception_class, reason = classify_exception(error)
                logger.warning(
                    "migration_statement_ignored sqlstate=%s exception_class=%s "
                    "reason=%s",
                    _sqlstate(error),
                    exception_class,
                    reason,
                )
                return None
            raise
        else:
            nested.commit()
            return result
        finally:
            depth -= 1

    sync_connection.execute = execute
    try:
        yield
    finally:
        sync_connection.execute = original_execute


def _legacy_table(sync_connection) -> Table | None:
    if not inspect(sync_connection).has_table("schema_version"):
        return None
    table = Table("schema_version", MetaData(), autoload_with=sync_connection)
    if "version" not in table.c:
        raise MigrationError("Legacy schema_version table has no version column")
    return table


def _legacy_versions(sync_connection, table: Table) -> list[int]:
    result = sync_connection.execute(select(table.c.version).order_by(table.c.version))
    try:
        return [int(value) for value in result.scalars()]
    finally:
        result.close()


def _legacy_revision(directory: Path, versions: list[int]) -> str:
    if versions != list(range(1, versions[-1] + 1)):
        raise MigrationError(f"Legacy schema versions are not contiguous: {versions}")
    script = ScriptDirectory.from_config(migration_config(directory))
    mapping: dict[int, str] = {}
    for revision in script.walk_revisions():
        match = _LEGACY_DOC_VERSION.match((revision.doc or "").strip())
        if match:
            mapping[int(match.group(1))] = revision.revision
    version = versions[-1]
    target = mapping.get(version)
    if target is None:
        raise MigrationError(
            f"Legacy schema version {version} has no matching Alembic revision"
        )
    return target


async def current_revision(dsn: str) -> str | None:
    """Return the database revision, or None when no Alembic history exists."""
    engine = create_null_pool_engine(dsn, timeout=3, command_timeout=30)
    try:
        async with engine.connect() as connection:
            return await connection.run_sync(_read_revision)
    finally:
        await engine.dispose()


async def apply_migrations(
    dsn: str,
    directory: Path | None = None,
    *,
    cipher: ChatCipher | None = None,
) -> list[str]:
    """Upgrade the database to the Alembic head and return applied revisions.

    Concurrent startups are serialized by a PostgreSQL advisory lock, matching
    the previous runner's behavior. A legacy database with an explicit
    ``schema_version`` history is stamped to the matching Alembic revision
    before upgrading, and existing/missing object errors are warnings.
    """
    path = directory or migration_directory()
    if not path.is_dir():
        raise MigrationError(f"Migration directory does not exist: {path}")
    head = head_revision(path)
    engine = create_null_pool_engine(dsn, timeout=3, command_timeout=30)
    try:
        async with engine.connect() as connection:
            await connection.execute(
                text("SELECT pg_advisory_lock(:key)"), {"key": _MIGRATION_LOCK_KEY}
            )
            await connection.commit()
            try:
                before = await connection.run_sync(_read_revision)

                def upgrade(sync_connection) -> None:
                    cfg = migration_config(path)
                    cfg.attributes["connection"] = sync_connection
                    cfg.attributes["cipher"] = cipher
                    if before is None:
                        legacy_table = _legacy_table(sync_connection)
                        if legacy_table is not None:
                            versions = _legacy_versions(sync_connection, legacy_table)
                            if versions:
                                target = _legacy_revision(path, versions)
                                logger.info(
                                    "legacy_schema_adopted version=%s revision=%s",
                                    versions[-1],
                                    target,
                                )
                                command.stamp(cfg, target)
                    with _quiet_statements(sync_connection):
                        command.upgrade(cfg, "head")

                await connection.run_sync(upgrade)
                await connection.commit()
                after = await connection.run_sync(_read_revision)
                if after != head:
                    raise MigrationError(
                        "Schema revision check failed after migration: "
                        f"expected {head}, found {after}"
                    )
                return [] if before == head else [head]
            finally:
                with suppress(Exception):
                    await connection.rollback()
                await connection.execute(
                    text("SELECT pg_advisory_unlock(:key)"),
                    {"key": _MIGRATION_LOCK_KEY},
                )
                await connection.commit()
    finally:
        await engine.dispose()


async def require_head(dsn: str, directory: Path | None = None) -> None:
    """Fail clearly when the database is not at the expected Alembic head."""
    path = directory or migration_directory()
    expected = head_revision(path)
    actual = await current_revision(dsn)
    if actual != expected:
        raise MigrationError(
            f"Unsupported primary chat schema: expected {expected}, found {actual}"
        )
