"""Server-wide UI locale persistence and resolution (ADR-034)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from sqlalchemy import insert, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_logging.redaction import classify_exception
from pda_persistence.db import session_scope
from pda_persistence.env_config import (
    DEFAULT_LOCALE,
    SUPPORTED_LOCALES,
    validate_locale,
)
from pda_persistence.install_config import (
    InstallConfig,
    InstallConfigError,
    load_install_config,
    write_install_config,
)
from pda_persistence.schema import settings

__all__ = [
    "DEFAULT_LOCALE",
    "SERVER_LOCALE_KEY",
    "SERVER_LOCALE_SCHEMA_VERSION",
    "SERVER_LOCALE_SCOPE",
    "SUPPORTED_LOCALES",
    "InMemoryServerLocaleStore",
    "PostgresServerLocaleStore",
    "ServerLocaleConflict",
    "ServerLocaleCorrupt",
    "ServerLocaleRecord",
    "ServerLocaleResolver",
    "ServerLocaleSnapshot",
    "ServerLocaleStore",
    "ServerLocaleUnavailable",
    "validate_locale",
]

SERVER_LOCALE_SCOPE = "server"
SERVER_LOCALE_KEY = "locale"
SERVER_LOCALE_SCHEMA_VERSION = 1

logger = logging.getLogger(__name__)

_DB_ERRORS = (SQLAlchemyError, OSError, TimeoutError, ValueError)


class ServerLocaleUnavailable(RuntimeError):
    """Server locale storage cannot be read or written."""


class ServerLocaleConflict(RuntimeError):
    """The caller's expected server locale version is stale."""

    def __init__(
        self,
        message: str,
        *,
        current_version: int,
        current_locale: str,
    ) -> None:
        super().__init__(message)
        self.current_version = current_version
        self.current_locale = current_locale


class ServerLocaleCorrupt(RuntimeError):
    """The stored server locale row is malformed."""

    def __init__(self, version: int) -> None:
        super().__init__(f"server locale row is corrupt (version={version})")
        self.version = version


@dataclass(frozen=True, slots=True)
class ServerLocaleRecord:
    locale: str
    version: int


@dataclass(frozen=True, slots=True)
class ServerLocaleSnapshot:
    locale: str
    version: int


@dataclass(frozen=True, slots=True)
class _DecodedLocaleRow:
    record: ServerLocaleRecord | None
    raw_version: int
    corrupt: bool


class ServerLocaleStore(Protocol):
    async def get(self) -> ServerLocaleRecord | None: ...

    async def sync_from_yaml(self, locale: str) -> ServerLocaleRecord: ...

    async def update_with_yaml(
        self,
        locale: str,
        *,
        expected_version: int,
        config_path: Path,
        now: datetime | None = None,
    ) -> ServerLocaleRecord: ...


def _require_aware(instant: datetime, name: str = "instant") -> None:
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")


def _with_server_locale(config: InstallConfig, locale: str) -> InstallConfig:
    return config.model_copy(
        update={"server": config.server.model_copy(update={"locale": locale})}
    )


async def _write_locale_row(
    session: AsyncSession,
    *,
    exists: bool,
    locale: str,
    version: int,
    now: datetime,
) -> None:
    payload = {"locale": locale}
    if not exists:
        await session.execute(
            insert(settings).values(
                scope=SERVER_LOCALE_SCOPE,
                key=SERVER_LOCALE_KEY,
                value=payload,
                schema_version=SERVER_LOCALE_SCHEMA_VERSION,
                version=version,
                updated_at=now,
            )
        )
        return
    await session.execute(
        update(settings)
        .where(
            settings.c.scope == SERVER_LOCALE_SCOPE,
            settings.c.key == SERVER_LOCALE_KEY,
        )
        .values(
            value=payload,
            schema_version=SERVER_LOCALE_SCHEMA_VERSION,
            version=version,
            updated_at=now,
        )
    )


class PostgresServerLocaleStore:
    """Persist the server locale in the single-owner ``settings`` table."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    def _decode_locale_row(self, row: Any) -> _DecodedLocaleRow:
        if row is None:
            return _DecodedLocaleRow(None, 0, False)
        version_value = row[0]
        raw_version = (
            version_value
            if isinstance(version_value, int) and not isinstance(version_value, bool)
            else 0
        )
        schema_version = row[2]
        if schema_version != SERVER_LOCALE_SCHEMA_VERSION or raw_version <= 0:
            return _DecodedLocaleRow(None, raw_version, True)
        value = row[1]
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError, TypeError:
                return _DecodedLocaleRow(None, raw_version, True)
        if not isinstance(value, dict):
            return _DecodedLocaleRow(None, raw_version, True)
        if set(value.keys()) != {"locale"}:
            return _DecodedLocaleRow(None, raw_version, True)
        raw_locale = value.get("locale")
        if not isinstance(raw_locale, str):
            return _DecodedLocaleRow(None, raw_version, True)
        try:
            cleaned = validate_locale(raw_locale)
        except ValueError:
            return _DecodedLocaleRow(None, raw_version, True)
        if cleaned != raw_locale:
            return _DecodedLocaleRow(None, raw_version, True)
        return _DecodedLocaleRow(
            ServerLocaleRecord(cleaned, raw_version), raw_version, False
        )

    async def get(self) -> ServerLocaleRecord | None:
        try:
            async with session_scope(self._sessions) as session:
                row = (
                    await session.execute(
                        select(
                            settings.c.version,
                            settings.c.value,
                            settings.c.schema_version,
                        ).where(
                            settings.c.scope == SERVER_LOCALE_SCOPE,
                            settings.c.key == SERVER_LOCALE_KEY,
                        )
                    )
                ).first()
        except _DB_ERRORS:
            raise ServerLocaleUnavailable from None
        decoded = self._decode_locale_row(row)
        if decoded.corrupt:
            raise ServerLocaleCorrupt(decoded.raw_version)
        return decoded.record

    async def sync_from_yaml(self, locale: str) -> ServerLocaleRecord:
        cleaned = validate_locale(locale)
        timestamp = datetime.now(UTC)
        try:
            async with session_scope(self._sessions) as session, session.begin():
                row = (
                    await session.execute(
                        select(
                            settings.c.version,
                            settings.c.value,
                            settings.c.schema_version,
                        )
                        .where(
                            settings.c.scope == SERVER_LOCALE_SCOPE,
                            settings.c.key == SERVER_LOCALE_KEY,
                        )
                        .with_for_update()
                    )
                ).first()
                decoded = self._decode_locale_row(row)
                if (
                    decoded.record is not None
                    and not decoded.corrupt
                    and decoded.record.locale == cleaned
                ):
                    return decoded.record
                new_version = 1 if row is None else max(decoded.raw_version, 0) + 1
                await _write_locale_row(
                    session,
                    exists=row is not None,
                    locale=cleaned,
                    version=new_version,
                    now=timestamp,
                )
                return ServerLocaleRecord(cleaned, new_version)
        except _DB_ERRORS:
            raise ServerLocaleUnavailable from None

    async def update_with_yaml(
        self,
        locale: str,
        *,
        expected_version: int,
        config_path: Path,
        now: datetime | None = None,
    ) -> ServerLocaleRecord:
        cleaned = validate_locale(locale)
        timestamp = now if now is not None else datetime.now(UTC)
        _require_aware(timestamp, name="now")
        async with session_scope(self._sessions) as session:
            try:
                row = (
                    await session.execute(
                        select(
                            settings.c.version,
                            settings.c.value,
                            settings.c.schema_version,
                        )
                        .where(
                            settings.c.scope == SERVER_LOCALE_SCOPE,
                            settings.c.key == SERVER_LOCALE_KEY,
                        )
                        .with_for_update()
                    )
                ).first()
            except _DB_ERRORS:
                raise ServerLocaleUnavailable from None
            decoded = self._decode_locale_row(row)
            record = decoded.record
            exposed = record.version if record is not None else 0
            if exposed != expected_version:
                raise ServerLocaleConflict(
                    "expected server locale version "
                    f"{expected_version}, found {exposed}",
                    current_version=exposed,
                    current_locale=(
                        record.locale if record is not None else DEFAULT_LOCALE
                    ),
                )
            previous_config = load_install_config(config_path)
            new_config = _with_server_locale(previous_config, cleaned)
            new_version = max(decoded.raw_version, 0) + 1
            try:
                await _write_locale_row(
                    session,
                    exists=row is not None,
                    locale=cleaned,
                    version=new_version,
                    now=timestamp,
                )
            except _DB_ERRORS:
                raise ServerLocaleUnavailable from None
            write_install_config(config_path, new_config)
            try:
                await session.commit()
            except _DB_ERRORS:
                try:
                    await session.rollback()
                except _DB_ERRORS:
                    logger.warning("server_locale_db_rollback_failed")
                try:
                    write_install_config(config_path, previous_config)
                except Exception as rollback_exc:  # noqa: BLE001 - rollback is best effort.
                    exception_class, reason = classify_exception(rollback_exc)
                    logger.error(
                        "server_locale_yaml_rollback_failed exception_class=%s "
                        "reason=%s",
                        exception_class,
                        reason,
                    )
                raise ServerLocaleUnavailable from None
            return ServerLocaleRecord(cleaned, new_version)


class InMemoryServerLocaleStore:
    def __init__(self) -> None:
        self._record: ServerLocaleRecord | None = None
        self._corrupt_version: int | None = None

    def corrupt(self, version: int) -> None:
        self._record = None
        self._corrupt_version = version

    async def get(self) -> ServerLocaleRecord | None:
        if self._corrupt_version is not None:
            raise ServerLocaleCorrupt(self._corrupt_version)
        return self._record

    async def sync_from_yaml(self, locale: str) -> ServerLocaleRecord:
        cleaned = validate_locale(locale)
        if self._corrupt_version is not None:
            new_version = max(self._corrupt_version, 0) + 1
        elif self._record is not None:
            if self._record.locale == cleaned:
                return self._record
            new_version = self._record.version + 1
        else:
            new_version = 1
        record = ServerLocaleRecord(cleaned, new_version)
        self._record = record
        self._corrupt_version = None
        return record

    async def update_with_yaml(
        self,
        locale: str,
        *,
        expected_version: int,
        config_path: Path,
        now: datetime | None = None,
    ) -> ServerLocaleRecord:
        cleaned = validate_locale(locale)
        timestamp = now if now is not None else datetime.now(UTC)
        _require_aware(timestamp, name="now")
        if self._corrupt_version is not None:
            exposed = 0
            raw_version = self._corrupt_version
            current_locale = DEFAULT_LOCALE
        elif self._record is not None:
            exposed = self._record.version
            raw_version = self._record.version
            current_locale = self._record.locale
        else:
            exposed = 0
            raw_version = 0
            current_locale = DEFAULT_LOCALE
        if exposed != expected_version:
            raise ServerLocaleConflict(
                f"expected server locale version {expected_version}, found {exposed}",
                current_version=exposed,
                current_locale=current_locale,
            )
        previous_config = load_install_config(config_path)
        new_config = _with_server_locale(previous_config, cleaned)
        new_version = max(raw_version, 0) + 1
        write_install_config(config_path, new_config)
        record = ServerLocaleRecord(cleaned, new_version)
        self._record = record
        self._corrupt_version = None
        return record


class ServerLocaleResolver:
    def __init__(
        self,
        store: ServerLocaleStore,
        config_path: Path,
        *,
        fallback_locale: str = DEFAULT_LOCALE,
    ) -> None:
        self._store = store
        self._config_path = config_path
        self._fallback_locale = validate_locale(fallback_locale)
        self._snapshot: ServerLocaleSnapshot | None = None
        self._pending_yaml_sync: str | None = None

    @property
    def initialized(self) -> bool:
        return self._snapshot is not None

    @property
    def snapshot(self) -> ServerLocaleSnapshot:
        if self._snapshot is None:
            raise RuntimeError("server locale resolver is not initialized")
        return self._snapshot

    @property
    def locale(self) -> str:
        return self.snapshot.locale

    def set_snapshot(self, snapshot: ServerLocaleSnapshot) -> None:
        cleaned = validate_locale(snapshot.locale)
        if (
            not isinstance(snapshot.version, int)
            or isinstance(snapshot.version, bool)
            or snapshot.version < 0
        ):
            raise ValueError("snapshot version must be a non-negative integer")
        self._snapshot = ServerLocaleSnapshot(locale=cleaned, version=snapshot.version)
        self._pending_yaml_sync = None

    def update_snapshot(
        self,
        snapshot: ServerLocaleSnapshot | ServerLocaleRecord | str,
        version: int | None = None,
    ) -> ServerLocaleSnapshot:
        if isinstance(snapshot, str):
            if version is None:
                raise ValueError("version is required when updating a locale string")
            snapshot = ServerLocaleSnapshot(snapshot, version)
        elif isinstance(snapshot, ServerLocaleRecord):
            snapshot = ServerLocaleSnapshot(snapshot.locale, snapshot.version)
        self.set_snapshot(snapshot)
        return self.snapshot

    def _snapshot_for(self, locale: str, version: int) -> ServerLocaleSnapshot:
        cleaned = validate_locale(locale)
        return ServerLocaleSnapshot(cleaned, version)

    async def initialize(self) -> ServerLocaleSnapshot:
        self._pending_yaml_sync = None
        try:
            config = load_install_config(self._config_path)
        except InstallConfigError as exc:
            if exc.code != "config_missing":
                logger.error("server_locale_yaml_invalid code=%s", exc.code)
            snapshot = await self._snapshot_without_yaml()
        else:
            try:
                record = await self._store.sync_from_yaml(config.server.locale)
            except ServerLocaleUnavailable:
                logger.warning("server_locale_db_sync_unavailable")
                self._pending_yaml_sync = config.server.locale
                snapshot = self._snapshot_for(config.server.locale, 0)
            else:
                snapshot = self._snapshot_for(record.locale, record.version)
        self._snapshot = snapshot
        return snapshot

    async def _snapshot_without_yaml(self) -> ServerLocaleSnapshot:
        try:
            record = await self._store.get()
        except ServerLocaleUnavailable:
            logger.warning("server_locale_db_unavailable")
            return self._snapshot_for(self._fallback_locale, 0)
        except ServerLocaleCorrupt as exc:
            logger.error("server_locale_db_corrupt version=%s", exc.version)
            return self._snapshot_for(self._fallback_locale, 0)
        if record is None:
            return self._snapshot_for(self._fallback_locale, 0)
        return self._snapshot_for(record.locale, record.version)

    async def resolve(self) -> ServerLocaleSnapshot:
        if self._pending_yaml_sync is not None:
            record = await self._store.sync_from_yaml(self._pending_yaml_sync)
            self._pending_yaml_sync = None
            snapshot = self._snapshot_for(record.locale, record.version)
            self._snapshot = snapshot
            return snapshot
        try:
            record = await self._store.get()
        except ServerLocaleCorrupt as exc:
            logger.error("server_locale_db_corrupt version=%s", exc.version)
            snapshot = self._load_yaml_fallback()
        else:
            if record is None:
                logger.warning("server_locale_db_missing")
                snapshot = self._load_yaml_fallback()
            else:
                snapshot = self._snapshot_for(record.locale, record.version)
        self._snapshot = snapshot
        return snapshot

    def _load_yaml_fallback(self) -> ServerLocaleSnapshot:
        try:
            config = load_install_config(self._config_path)
        except InstallConfigError as exc:
            logger.error("server_locale_yaml_invalid code=%s", exc.code)
            return self._snapshot_for(self._fallback_locale, 0)
        return self._snapshot_for(config.server.locale, 0)
