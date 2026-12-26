"""Server-wide IANA timezone persistence and resolution (ADR-033)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

from sqlalchemy import insert, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from pda_persistence.db import session_scope
from pda_persistence.env_config import DEFAULT_TIMEZONE, validate_timezone
from pda_persistence.install_config import (
    InstallConfigError,
    load_install_config,
    write_install_config,
)
from pda_persistence.schema import settings

SERVER_TIMEZONE_SCOPE = "server"
SERVER_TIMEZONE_KEY = "timezone"
SERVER_TIMEZONE_SCHEMA_VERSION = 1

logger = logging.getLogger(__name__)


class ServerTimezoneUnavailable(RuntimeError):
    """Server timezone storage cannot be read or written."""


class ServerTimezoneConflict(RuntimeError):
    """The caller's expected server timezone version is stale."""


class ServerTimezoneCorrupt(RuntimeError):
    """The stored server timezone row is malformed."""

    def __init__(self, version: int) -> None:
        super().__init__(f"server timezone row is corrupt (version={version})")
        self.version = version


@dataclass(frozen=True, slots=True)
class ServerTimezoneRecord:
    timezone: str
    version: int


@dataclass(frozen=True, slots=True)
class ServerTimezoneSnapshot:
    timezone: str
    version: int
    zone: ZoneInfo


class ServerTimezoneStore(Protocol):
    async def get(self) -> ServerTimezoneRecord | None: ...

    async def sync_from_yaml(self, timezone: str) -> ServerTimezoneRecord: ...

    async def update_with_yaml(
        self,
        timezone: str,
        *,
        expected_version: int,
        config_path: Path,
        now: datetime | None = None,
    ) -> ServerTimezoneRecord: ...


def _require_aware(instant: datetime) -> None:
    if instant.tzinfo is None or instant.utcoffset() is None:
        raise ValueError("instant must be timezone-aware")


class PostgresServerTimezoneStore:
    """Persist the server timezone in the single-owner ``settings`` table."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = session_factory

    def _decode_timezone_row(
        self, row: Any
    ) -> tuple[ServerTimezoneRecord | None, int, bool]:
        if row is None:
            return None, 0, False
        version_value = row[0]
        raw_version = (
            version_value
            if isinstance(version_value, int) and not isinstance(version_value, bool)
            else 0
        )
        schema_version = row[2]
        if schema_version != SERVER_TIMEZONE_SCHEMA_VERSION or raw_version <= 0:
            return None, raw_version, True
        value = row[1]
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError, TypeError:
                return None, raw_version, True
        if not isinstance(value, dict):
            return None, raw_version, True
        if set(value.keys()) != {"timezone"}:
            return None, raw_version, True
        raw_timezone = value.get("timezone")
        if not isinstance(raw_timezone, str):
            return None, raw_version, True
        try:
            cleaned = validate_timezone(raw_timezone)
        except ValueError:
            return None, raw_version, True
        if cleaned != raw_timezone:
            return None, raw_version, True
        return ServerTimezoneRecord(cleaned, raw_version), raw_version, False

    async def get(self) -> ServerTimezoneRecord | None:
        try:
            async with session_scope(self._sessions) as session:
                row = (
                    await session.execute(
                        select(
                            settings.c.version,
                            settings.c.value,
                            settings.c.schema_version,
                        ).where(
                            settings.c.scope == SERVER_TIMEZONE_SCOPE,
                            settings.c.key == SERVER_TIMEZONE_KEY,
                        )
                    )
                ).first()
        except SQLAlchemyError, OSError, TimeoutError, ValueError:
            raise ServerTimezoneUnavailable from None
        record, raw_version, corrupt = self._decode_timezone_row(row)
        if corrupt:
            raise ServerTimezoneCorrupt(raw_version)
        return record

    async def sync_from_yaml(self, timezone: str) -> ServerTimezoneRecord:
        cleaned = validate_timezone(timezone)
        timestamp = datetime.now(UTC)
        payload = {"timezone": cleaned}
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
                            settings.c.scope == SERVER_TIMEZONE_SCOPE,
                            settings.c.key == SERVER_TIMEZONE_KEY,
                        )
                        .with_for_update()
                    )
                ).first()
                record, raw_version, corrupt = self._decode_timezone_row(row)
                if record is not None and not corrupt and record.timezone == cleaned:
                    return record
                if row is None:
                    await session.execute(
                        insert(settings).values(
                            scope=SERVER_TIMEZONE_SCOPE,
                            key=SERVER_TIMEZONE_KEY,
                            value=payload,
                            schema_version=SERVER_TIMEZONE_SCHEMA_VERSION,
                            version=1,
                            updated_at=timestamp,
                        )
                    )
                    return ServerTimezoneRecord(cleaned, 1)
                new_version = raw_version + 1
                await session.execute(
                    update(settings)
                    .where(
                        settings.c.scope == SERVER_TIMEZONE_SCOPE,
                        settings.c.key == SERVER_TIMEZONE_KEY,
                    )
                    .values(
                        value=payload,
                        schema_version=SERVER_TIMEZONE_SCHEMA_VERSION,
                        version=new_version,
                        updated_at=timestamp,
                    )
                )
                return ServerTimezoneRecord(cleaned, new_version)
        except SQLAlchemyError, OSError, TimeoutError, ValueError:
            raise ServerTimezoneUnavailable from None

    async def update_with_yaml(
        self,
        timezone: str,
        *,
        expected_version: int,
        config_path: Path,
        now: datetime | None = None,
    ) -> ServerTimezoneRecord:
        cleaned = validate_timezone(timezone)
        timestamp = now if now is not None else datetime.now(UTC)
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        payload = {"timezone": cleaned}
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
                            settings.c.scope == SERVER_TIMEZONE_SCOPE,
                            settings.c.key == SERVER_TIMEZONE_KEY,
                        )
                        .with_for_update()
                    )
                ).first()
            except SQLAlchemyError, OSError, TimeoutError, ValueError:
                raise ServerTimezoneUnavailable from None
            record, raw_version, _corrupt = self._decode_timezone_row(row)
            exposed = record.version if record is not None else 0
            if exposed != expected_version:
                raise ServerTimezoneConflict(
                    "expected server timezone version "
                    f"{expected_version}, found {exposed}"
                )
            previous_config = load_install_config(config_path)
            new_config = previous_config.model_copy(
                update={
                    "server": previous_config.server.model_copy(
                        update={"timezone": cleaned}
                    )
                }
            )
            new_version = 1 if raw_version == 0 else raw_version + 1
            try:
                if row is None:
                    await session.execute(
                        insert(settings).values(
                            scope=SERVER_TIMEZONE_SCOPE,
                            key=SERVER_TIMEZONE_KEY,
                            value=payload,
                            schema_version=SERVER_TIMEZONE_SCHEMA_VERSION,
                            version=new_version,
                            updated_at=timestamp,
                        )
                    )
                else:
                    await session.execute(
                        update(settings)
                        .where(
                            settings.c.scope == SERVER_TIMEZONE_SCOPE,
                            settings.c.key == SERVER_TIMEZONE_KEY,
                        )
                        .values(
                            value=payload,
                            schema_version=SERVER_TIMEZONE_SCHEMA_VERSION,
                            version=new_version,
                            updated_at=timestamp,
                        )
                    )
            except SQLAlchemyError, OSError, TimeoutError, ValueError:
                raise ServerTimezoneUnavailable from None
            write_install_config(config_path, new_config)
            try:
                await session.commit()
            except SQLAlchemyError, OSError, TimeoutError, ValueError:
                try:
                    await session.rollback()
                except SQLAlchemyError, OSError, TimeoutError, ValueError:
                    logger.warning("server_timezone_db_rollback_failed")
                try:
                    write_install_config(config_path, previous_config)
                except Exception:
                    logger.exception("server_timezone_yaml_rollback_failed")
                raise ServerTimezoneUnavailable from None
            return ServerTimezoneRecord(cleaned, new_version)


class InMemoryServerTimezoneStore:
    def __init__(self) -> None:
        self._record: ServerTimezoneRecord | None = None
        self._corrupt_version: int | None = None

    def corrupt(self, version: int) -> None:
        self._record = None
        self._corrupt_version = version

    async def get(self) -> ServerTimezoneRecord | None:
        if self._corrupt_version is not None:
            raise ServerTimezoneCorrupt(self._corrupt_version)
        return self._record

    async def sync_from_yaml(self, timezone: str) -> ServerTimezoneRecord:
        cleaned = validate_timezone(timezone)
        if self._corrupt_version is not None:
            new_version = self._corrupt_version + 1
        elif self._record is not None:
            if self._record.timezone == cleaned:
                return self._record
            new_version = self._record.version + 1
        else:
            new_version = 1
        record = ServerTimezoneRecord(cleaned, new_version)
        self._record = record
        self._corrupt_version = None
        return record

    async def update_with_yaml(
        self,
        timezone: str,
        *,
        expected_version: int,
        config_path: Path,
        now: datetime | None = None,
    ) -> ServerTimezoneRecord:
        cleaned = validate_timezone(timezone)
        if now is not None and (now.tzinfo is None or now.utcoffset() is None):
            raise ValueError("now must be timezone-aware")
        if self._corrupt_version is not None:
            exposed = 0
            raw_version = self._corrupt_version
        elif self._record is not None:
            exposed = self._record.version
            raw_version = self._record.version
        else:
            exposed = 0
            raw_version = 0
        if exposed != expected_version:
            raise ServerTimezoneConflict(
                f"expected server timezone version {expected_version}, found {exposed}"
            )
        previous_config = load_install_config(config_path)
        new_config = previous_config.model_copy(
            update={
                "server": previous_config.server.model_copy(
                    update={"timezone": cleaned}
                )
            }
        )
        new_version = 1 if raw_version == 0 else raw_version + 1
        write_install_config(config_path, new_config)
        record = ServerTimezoneRecord(cleaned, new_version)
        self._record = record
        self._corrupt_version = None
        return record


class ServerTimezoneResolver:
    def __init__(
        self,
        store: ServerTimezoneStore,
        config_path: Path,
        *,
        fallback_timezone: str = DEFAULT_TIMEZONE,
    ) -> None:
        self._store = store
        self._config_path = config_path
        self._fallback_timezone = validate_timezone(fallback_timezone)
        self._snapshot: ServerTimezoneSnapshot | None = None

    @property
    def initialized(self) -> bool:
        return self._snapshot is not None

    @property
    def snapshot(self) -> ServerTimezoneSnapshot:
        if self._snapshot is None:
            raise RuntimeError("server timezone resolver is not initialized")
        return self._snapshot

    @property
    def timezone_name(self) -> str:
        return self.snapshot.timezone

    @property
    def zoneinfo(self) -> ZoneInfo:
        return self.snapshot.zone

    def set_snapshot(self, snapshot: ServerTimezoneSnapshot) -> None:
        cleaned = validate_timezone(snapshot.timezone)
        if (
            not isinstance(snapshot.version, int)
            or isinstance(snapshot.version, bool)
            or snapshot.version < 0
        ):
            raise ValueError("snapshot version must be a non-negative integer")
        self._snapshot = ServerTimezoneSnapshot(
            timezone=cleaned,
            version=snapshot.version,
            zone=ZoneInfo(cleaned),
        )

    def _snapshot_for(self, timezone: str, version: int) -> ServerTimezoneSnapshot:
        cleaned = validate_timezone(timezone)
        return ServerTimezoneSnapshot(cleaned, version, ZoneInfo(cleaned))

    async def initialize(self) -> ServerTimezoneSnapshot:
        try:
            config = load_install_config(self._config_path)
        except InstallConfigError as exc:
            if exc.code != "config_missing":
                logger.error("server_timezone_yaml_invalid code=%s", exc.code)
            snapshot = await self._snapshot_without_yaml()
        else:
            try:
                record = await self._store.sync_from_yaml(config.server.timezone)
            except ServerTimezoneUnavailable:
                logger.warning("server_timezone_db_sync_unavailable")
                snapshot = self._snapshot_for(config.server.timezone, 0)
            else:
                snapshot = self._snapshot_for(record.timezone, record.version)
        self._snapshot = snapshot
        return snapshot

    async def _snapshot_without_yaml(self) -> ServerTimezoneSnapshot:
        try:
            record = await self._store.get()
        except ServerTimezoneUnavailable:
            logger.warning("server_timezone_db_unavailable")
            return self._snapshot_for(self._fallback_timezone, 0)
        except ServerTimezoneCorrupt as exc:
            logger.error("server_timezone_db_corrupt version=%s", exc.version)
            return self._snapshot_for(self._fallback_timezone, 0)
        if record is None:
            return self._snapshot_for(self._fallback_timezone, 0)
        return self._snapshot_for(record.timezone, record.version)

    async def resolve(self) -> ServerTimezoneSnapshot:
        try:
            record = await self._store.get()
        except ServerTimezoneCorrupt as exc:
            logger.error("server_timezone_db_corrupt version=%s", exc.version)
            snapshot = self._load_yaml_fallback()
        else:
            if record is None:
                logger.warning("server_timezone_db_missing")
                snapshot = self._load_yaml_fallback()
            else:
                snapshot = self._snapshot_for(record.timezone, record.version)
        self._snapshot = snapshot
        return snapshot

    def _load_yaml_fallback(self) -> ServerTimezoneSnapshot:
        try:
            config = load_install_config(self._config_path)
        except InstallConfigError as exc:
            logger.error("server_timezone_yaml_invalid code=%s", exc.code)
            return self._snapshot_for(self._fallback_timezone, 0)
        return self._snapshot_for(config.server.timezone, 0)

    def now_local(self) -> datetime:
        return datetime.now(self.zoneinfo)

    def to_local(self, instant: datetime) -> datetime:
        _require_aware(instant)
        return instant.astimezone(self.zoneinfo)

    def local_date(self, instant: datetime | None = None) -> date:
        if instant is None:
            return self.now_local().date()
        return self.to_local(instant).date()

    def day_utc_bounds(self, day: date) -> tuple[datetime, datetime]:
        zone = self.zoneinfo
        start = datetime(day.year, day.month, day.day, tzinfo=zone).astimezone(UTC)
        next_day = day + timedelta(days=1)
        end = datetime(
            next_day.year, next_day.month, next_day.day, tzinfo=zone
        ).astimezone(UTC)
        return start, end

    def utc_offset_label(self, instant: datetime | None = None) -> str:
        if instant is None:
            local = self.now_local()
        else:
            local = self.to_local(instant)
        offset = local.utcoffset()
        if offset is None:
            raise ValueError("instant must be timezone-aware")
        total_minutes = int(offset.total_seconds() // 60)
        sign = "+" if total_minutes >= 0 else "-"
        hours, minutes = divmod(abs(total_minutes), 60)
        if minutes:
            return f"UTC{sign}{hours}:{minutes:02d}"
        return f"UTC{sign}{hours}"
