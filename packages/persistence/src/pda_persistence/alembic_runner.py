"""Async Alembic upgrade path shared by startup, tooling and tests (ADR-023)."""

from __future__ import annotations

import logging
from contextlib import suppress
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import text

from pda_persistence.db import create_null_pool_engine

_MIGRATION_LOCK_KEY = 8162293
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


async def current_revision(dsn: str) -> str | None:
    """Return the database revision, or None when no Alembic history exists."""
    engine = create_null_pool_engine(dsn, timeout=3, command_timeout=30)
    try:
        async with engine.connect() as connection:
            return await connection.run_sync(_read_revision)
    finally:
        await engine.dispose()


async def apply_migrations(
    dsn: str, directory: Path | None = None
) -> list[str]:
    """Upgrade the database to the Alembic head and return applied revisions.

    Concurrent startups are serialized by a PostgreSQL advisory lock, matching
    the previous runner's behavior.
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
