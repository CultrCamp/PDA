"""Server timezone persistence, resolver, and YAML coordination tests."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Self, cast
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import delete, insert, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_persistence import server_timezone as server_timezone_module
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import (
    InstallConfig,
    InstallConfigError,
    InstallProviderConfig,
    load_install_config,
    write_install_config,
)
from pda_persistence.schema import settings
from pda_persistence.server_timezone import (
    SERVER_TIMEZONE_KEY,
    SERVER_TIMEZONE_SCOPE,
    InMemoryServerTimezoneStore,
    PostgresServerTimezoneStore,
    ServerTimezoneConflict,
    ServerTimezoneCorrupt,
    ServerTimezoneRecord,
    ServerTimezoneResolver,
    ServerTimezoneSnapshot,
    ServerTimezoneUnavailable,
)

SECRET_API_KEY = "sk-timezone-secret-never-log"
SECRET_DB_PASSWORD = "db-timezone-secret-never-log"


class _UnusedStore:
    async def get(self):
        raise NotImplementedError

    async def sync_from_yaml(self, timezone: str):
        raise NotImplementedError

    async def update_with_yaml(
        self,
        timezone: str,
        *,
        expected_version: int,
        config_path: Path,
        now: datetime | None = None,
    ):
        raise NotImplementedError


def _resolver(timezone: str) -> ServerTimezoneResolver:
    resolver = ServerTimezoneResolver(_UnusedStore(), Path("unused.yaml"))
    resolver.set_snapshot(ServerTimezoneSnapshot(timezone, 3, ZoneInfo(timezone)))
    return resolver


def test_resolver_requires_initialized_snapshot() -> None:
    resolver = ServerTimezoneResolver(
        _UnusedStore(), Path("unused.yaml"), fallback_timezone="UTC"
    )
    assert resolver.initialized is False
    with pytest.raises(RuntimeError):
        _ = resolver.snapshot
    with pytest.raises(RuntimeError):
        _ = resolver.timezone_name
    with pytest.raises(RuntimeError):
        _ = resolver.zoneinfo


def test_resolver_day_utc_bounds_falls_back_when_uninitialized() -> None:
    resolver = ServerTimezoneResolver(
        _UnusedStore(), Path("unused.yaml"), fallback_timezone="Asia/Seoul"
    )
    assert resolver.initialized is False
    start, end = resolver.day_utc_bounds(date(2026, 1, 1))
    assert start == datetime(2025, 12, 31, 15, 0, tzinfo=UTC)
    assert end == datetime(2026, 1, 1, 15, 0, tzinfo=UTC)
    fallback_start, fallback_end = ServerTimezoneResolver.day_utc_bounds_for_timezone(
        date(2026, 1, 1), "Asia/Seoul"
    )
    assert (fallback_start, fallback_end) == (start, end)


def test_resolver_set_snapshot_validates_timezone_and_version() -> None:
    resolver = ServerTimezoneResolver(_UnusedStore(), Path("unused.yaml"))
    assert resolver.initialized is False

    with pytest.raises(ValueError):
        resolver.set_snapshot(ServerTimezoneSnapshot("Mars/Phobos", 0, ZoneInfo("UTC")))
    with pytest.raises(ValueError):
        resolver.set_snapshot(
            ServerTimezoneSnapshot("Asia/Seoul", -1, ZoneInfo("Asia/Seoul"))
        )
    assert resolver.initialized is False

    resolver.set_snapshot(
        ServerTimezoneSnapshot("Asia/Seoul", 0, ZoneInfo("Asia/Seoul"))
    )
    assert resolver.initialized is True
    assert resolver.snapshot == ServerTimezoneSnapshot(
        "Asia/Seoul", 0, ZoneInfo("Asia/Seoul")
    )
    assert resolver.timezone_name == "Asia/Seoul"
    assert resolver.zoneinfo == ZoneInfo("Asia/Seoul")


def test_resolver_converts_aware_instants_and_rejects_naive() -> None:
    resolver = _resolver("Asia/Seoul")
    instant = datetime(2026, 1, 1, 15, 30, tzinfo=UTC)

    local = resolver.to_local(instant)
    assert local == datetime(2026, 1, 2, 0, 30, tzinfo=ZoneInfo("Asia/Seoul"))
    assert local.tzinfo == ZoneInfo("Asia/Seoul")
    assert resolver.local_date(instant) == date(2026, 1, 2)
    assert resolver.local_date(datetime(2026, 1, 1, 14, 59, tzinfo=UTC)) == date(
        2026, 1, 1
    )

    now_local = resolver.now_local()
    assert now_local.tzinfo == ZoneInfo("Asia/Seoul")
    assert resolver.local_date() == now_local.date()

    naive = datetime(2026, 1, 1, 12, 0)
    with pytest.raises(ValueError):
        resolver.to_local(naive)
    with pytest.raises(ValueError):
        resolver.local_date(naive)
    with pytest.raises(ValueError):
        resolver.utc_offset_label(naive)


@pytest.mark.parametrize(
    ("timezone", "day", "expected_start", "expected_end"),
    [
        (
            "Asia/Seoul",
            date(2026, 1, 1),
            datetime(2025, 12, 31, 15, 0, tzinfo=UTC),
            datetime(2026, 1, 1, 15, 0, tzinfo=UTC),
        ),
        # DST starts: local day is 23 hours long.
        (
            "America/New_York",
            date(2026, 3, 8),
            datetime(2026, 3, 8, 5, 0, tzinfo=UTC),
            datetime(2026, 3, 9, 4, 0, tzinfo=UTC),
        ),
        # DST ends: local day is 25 hours long.
        (
            "America/New_York",
            date(2026, 11, 1),
            datetime(2026, 11, 1, 4, 0, tzinfo=UTC),
            datetime(2026, 11, 2, 5, 0, tzinfo=UTC),
        ),
        # Midnight does not exist on DST start; day begins at 01:00 local.
        (
            "America/Sao_Paulo",
            date(2018, 11, 4),
            datetime(2018, 11, 4, 3, 0, tzinfo=UTC),
            datetime(2018, 11, 5, 2, 0, tzinfo=UTC),
        ),
        # Ambiguous midnight picks the earlier occurrence (fold=0).
        (
            "America/Havana",
            date(2016, 11, 6),
            datetime(2016, 11, 6, 4, 0, tzinfo=UTC),
            datetime(2016, 11, 7, 5, 0, tzinfo=UTC),
        ),
        # Pacific/Apia skipped 2011-12-30 entirely.
        (
            "Pacific/Apia",
            date(2011, 12, 30),
            datetime(2011, 12, 30, 10, 0, tzinfo=UTC),
            datetime(2011, 12, 30, 10, 0, tzinfo=UTC),
        ),
        (
            "Pacific/Apia",
            date(2011, 12, 31),
            datetime(2011, 12, 30, 10, 0, tzinfo=UTC),
            datetime(2011, 12, 31, 10, 0, tzinfo=UTC),
        ),
    ],
)
def test_resolver_day_utc_bounds_handles_dst_and_skipped_dates(
    timezone: str,
    day: date,
    expected_start: datetime,
    expected_end: datetime,
) -> None:
    resolver = _resolver(timezone)
    start, end = resolver.day_utc_bounds(day)
    assert start == expected_start
    assert end == expected_end
    assert start.tzinfo == UTC
    assert end.tzinfo == UTC
    assert start < end or timezone == "Pacific/Apia"


@pytest.mark.parametrize(
    ("timezone", "instant", "expected"),
    [
        ("Asia/Seoul", datetime(2026, 1, 1, 0, 0, tzinfo=UTC), "UTC+9"),
        ("Asia/Kolkata", datetime(2026, 1, 1, 0, 0, tzinfo=UTC), "UTC+5:30"),
        (
            "America/New_York",
            datetime(2026, 1, 15, 12, 0, tzinfo=UTC),
            "UTC-5",
        ),
        (
            "America/New_York",
            datetime(2026, 7, 15, 12, 0, tzinfo=UTC),
            "UTC-4",
        ),
        ("America/St_Johns", datetime(2026, 1, 15, 12, 0, tzinfo=UTC), "UTC-3:30"),
        ("UTC", datetime(2026, 1, 1, 0, 0, tzinfo=UTC), "UTC+0"),
    ],
)
def test_resolver_utc_offset_label(
    timezone: str, instant: datetime, expected: str
) -> None:
    resolver = _resolver(timezone)
    assert resolver.utc_offset_label(instant) == expected
    assert resolver.utc_offset_label().startswith("UTC")


def _config(timezone: str = "Asia/Seoul") -> InstallConfig:
    return InstallConfig(
        schema_version=1,
        server=ServerEnvConfig(
            postgres_host="db.example.test",
            postgres_port=5432,
            postgres_database="pda",
            postgres_username="owner",
            postgres_password=SECRET_DB_PASSWORD,
            origin="https://companion.example.test",
            timezone=timezone,
        ),
        providers=(
            InstallProviderConfig(
                provider_key="primary",
                adapter_type="openai_compatible",
                endpoint="https://llm.example.test/v1",
                capabilities=["llm"],
                capability_models={"llm": "model-a"},
                api_key=SECRET_API_KEY,
            ),
        ),
    )


def _write_config(path: Path, timezone: str = "Asia/Seoul") -> InstallConfig:
    config = _config(timezone)
    write_install_config(path, config)
    return config


class _UnavailableStore:
    async def get(self) -> ServerTimezoneRecord | None:
        raise ServerTimezoneUnavailable

    async def sync_from_yaml(self, timezone: str) -> ServerTimezoneRecord:
        raise ServerTimezoneUnavailable

    async def update_with_yaml(
        self,
        timezone: str,
        *,
        expected_version: int,
        config_path: Path,
        now: datetime | None = None,
    ) -> ServerTimezoneRecord:
        raise ServerTimezoneUnavailable


def test_in_memory_store_contract(tmp_path: Path) -> None:
    asyncio.run(_exercise_in_memory_store(tmp_path))


async def _exercise_in_memory_store(tmp_path: Path) -> None:
    store = InMemoryServerTimezoneStore()
    config_path = tmp_path / "config.yaml"
    _write_config(config_path, "Asia/Seoul")
    assert await store.get() is None

    assert await store.sync_from_yaml(" Asia/Seoul ") == ServerTimezoneRecord(
        "Asia/Seoul", 1
    )
    assert await store.sync_from_yaml("Asia/Seoul") == ServerTimezoneRecord(
        "Asia/Seoul", 1
    )
    assert await store.sync_from_yaml("Europe/Berlin") == ServerTimezoneRecord(
        "Europe/Berlin", 2
    )
    with pytest.raises(ValueError):
        await store.sync_from_yaml("Mars/Phobos")

    record = await store.update_with_yaml(
        "America/New_York",
        expected_version=2,
        config_path=config_path,
        now=datetime(2026, 12, 26, 1, 2, 3, tzinfo=UTC),
    )
    assert record == ServerTimezoneRecord("America/New_York", 3)
    assert await store.get() == record
    loaded = load_install_config(config_path)
    assert loaded.server.timezone == "America/New_York"
    assert loaded.server.postgres_password == SECRET_DB_PASSWORD
    assert loaded.providers[0].api_key == SECRET_API_KEY
    if os.name != "nt":
        assert stat.S_IMODE(config_path.stat().st_mode) == 0o600

    with pytest.raises(ServerTimezoneConflict):
        await store.update_with_yaml(
            "Asia/Seoul", expected_version=2, config_path=config_path
        )
    assert await store.get() == record
    assert load_install_config(config_path).server.timezone == "America/New_York"

    with pytest.raises(ValueError):
        await store.update_with_yaml(
            "Asia/Seoul",
            expected_version=3,
            config_path=config_path,
            now=datetime(2026, 1, 1, 0, 0),
        )
    with pytest.raises(ValueError):
        await store.update_with_yaml(
            "Mars/Phobos", expected_version=3, config_path=config_path
        )

    store.corrupt(7)
    with pytest.raises(ServerTimezoneCorrupt) as corrupt_error:
        await store.get()
    assert corrupt_error.value.version == 7
    with pytest.raises(ServerTimezoneConflict):
        await store.update_with_yaml(
            "Asia/Seoul", expected_version=7, config_path=config_path
        )
    repaired = await store.update_with_yaml(
        "Asia/Seoul", expected_version=0, config_path=config_path
    )
    assert repaired == ServerTimezoneRecord("Asia/Seoul", 8)
    assert await store.get() == repaired

    store.corrupt(-5)
    assert await store.sync_from_yaml("Europe/Berlin") == ServerTimezoneRecord(
        "Europe/Berlin", 1
    )
    store.corrupt(-3)
    assert await store.update_with_yaml(
        "Asia/Seoul", expected_version=0, config_path=config_path
    ) == ServerTimezoneRecord("Asia/Seoul", 1)


def test_in_memory_store_preserves_state_when_yaml_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> None:
        store = InMemoryServerTimezoneStore()
        config_path = tmp_path / "config.yaml"
        _write_config(config_path, "Asia/Seoul")
        original = await store.sync_from_yaml("Asia/Seoul")

        def fail_write(_path: Path, _config: InstallConfig) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(server_timezone_module, "write_install_config", fail_write)
        with pytest.raises(OSError):
            await store.update_with_yaml(
                "Europe/Berlin", expected_version=1, config_path=config_path
            )
        assert await store.get() == original
        assert load_install_config(config_path).server.timezone == "Asia/Seoul"

    asyncio.run(run())


async def _read_settings_row(sessions: Any) -> Any:
    async with sessions() as session:
        return (
            await session.execute(
                select(
                    settings.c.value,
                    settings.c.schema_version,
                    settings.c.version,
                    settings.c.updated_at,
                ).where(
                    settings.c.scope == SERVER_TIMEZONE_SCOPE,
                    settings.c.key == SERVER_TIMEZONE_KEY,
                )
            )
        ).first()


def test_postgres_store_sync_update_conflict_and_yaml_preservation(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_postgres_store(postgres_dsn, tmp_path))


async def _exercise_postgres_store(dsn: str, tmp_path: Path) -> None:
    assert await apply_migrations(dsn, Path("migrations"))
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    config_path = tmp_path / "deploy" / "config.yaml"
    previous_config = _write_config(config_path, "Asia/Seoul")
    try:
        store = PostgresServerTimezoneStore(sessions)
        assert await store.get() is None

        first = await store.sync_from_yaml(" Asia/Seoul ")
        assert first == ServerTimezoneRecord("Asia/Seoul", 1)
        assert await store.get() == first
        row = await _read_settings_row(sessions)
        assert row is not None
        assert row[0] == {"timezone": "Asia/Seoul"}
        assert row[1] == 1
        assert row[2] == 1
        updated_at = row[3]

        await asyncio.sleep(0.05)
        again = await store.sync_from_yaml("Asia/Seoul")
        assert again == first
        unchanged = await _read_settings_row(sessions)
        assert unchanged is not None
        assert unchanged[2] == 1
        assert unchanged[3] == updated_at

        changed = await store.sync_from_yaml("Europe/Berlin")
        assert changed == ServerTimezoneRecord("Europe/Berlin", 2)

        timestamp = datetime(2026, 12, 26, 1, 2, 3, tzinfo=UTC)
        updated = await store.update_with_yaml(
            "America/New_York",
            expected_version=2,
            config_path=config_path,
            now=timestamp,
        )
        assert updated == ServerTimezoneRecord("America/New_York", 3)
        assert await store.get() == updated
        row = await _read_settings_row(sessions)
        assert row is not None
        assert row[0] == {"timezone": "America/New_York"}
        assert row[1] == 1
        assert row[2] == 3
        assert row[3] == timestamp

        loaded = load_install_config(config_path)
        assert loaded.server.timezone == "America/New_York"
        assert loaded.server.postgres_password == SECRET_DB_PASSWORD
        assert loaded.server.postgres_host == previous_config.server.postgres_host
        assert loaded.server.origin == previous_config.server.origin
        assert loaded.providers == previous_config.providers
        assert loaded.providers[0].api_key == SECRET_API_KEY
        if os.name != "nt":
            assert stat.S_IMODE(config_path.stat().st_mode) == 0o600

        with pytest.raises(ServerTimezoneConflict):
            await store.update_with_yaml(
                "Asia/Seoul", expected_version=2, config_path=config_path
            )
        assert await store.get() == updated
        assert load_install_config(config_path).server.timezone == "America/New_York"

        with pytest.raises(ValueError):
            await store.update_with_yaml(
                "Mars/Phobos", expected_version=3, config_path=config_path
            )
        with pytest.raises(ValueError):
            await store.update_with_yaml(
                "Asia/Seoul",
                expected_version=3,
                config_path=config_path,
                now=datetime(2026, 1, 1, 0, 0),
            )
        assert await store.get() == updated
        assert load_install_config(config_path).server.timezone == "America/New_York"

        missing = tmp_path / "missing.yaml"
        with pytest.raises(InstallConfigError) as missing_error:
            await store.update_with_yaml(
                "Asia/Seoul", expected_version=3, config_path=missing
            )
        assert missing_error.value.code == "config_missing"
        assert await store.get() == updated
    finally:
        await engine.dispose()


def test_postgres_store_detects_and_repairs_corrupt_rows(
    postgres_dsn: str, tmp_path: Path
) -> None:
    asyncio.run(_exercise_postgres_corrupt(postgres_dsn, tmp_path))


async def _exercise_postgres_corrupt(dsn: str, tmp_path: Path) -> None:
    assert await apply_migrations(dsn, Path("migrations"))
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    config_path = tmp_path / "config.yaml"
    _write_config(config_path, "Asia/Seoul")
    corrupt_values: list[object] = [
        "not-a-dict",
        "{broken json",
        {"timezone": "Mars/Phobos"},
        {"timezone": " Asia/Seoul "},
        {"timezone": 123},
        {"timezone": "Asia/Seoul", "extra": True},
        {},
        ["Asia/Seoul"],
    ]
    try:
        store = PostgresServerTimezoneStore(sessions)
        async with sessions() as session, session.begin():
            await session.execute(
                insert(settings).values(
                    scope=SERVER_TIMEZONE_SCOPE,
                    key=SERVER_TIMEZONE_KEY,
                    value=json.dumps({"timezone": "Europe/Berlin"}),
                    schema_version=1,
                    version=4,
                    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        assert await store.get() == ServerTimezoneRecord("Europe/Berlin", 4)

        for corrupt_value in corrupt_values:
            async with sessions() as session, session.begin():
                await session.execute(
                    delete(settings).where(
                        settings.c.scope == SERVER_TIMEZONE_SCOPE,
                        settings.c.key == SERVER_TIMEZONE_KEY,
                    )
                )
                await session.execute(
                    insert(settings).values(
                        scope=SERVER_TIMEZONE_SCOPE,
                        key=SERVER_TIMEZONE_KEY,
                        value=corrupt_value,
                        schema_version=1,
                        version=7,
                        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                    )
                )
            with pytest.raises(ServerTimezoneCorrupt) as corrupt_error:
                await store.get()
            assert corrupt_error.value.version == 7
            repaired = await store.sync_from_yaml("Asia/Seoul")
            assert repaired == ServerTimezoneRecord("Asia/Seoul", 8)
            assert await store.get() == repaired

        # A corrupt row still allows an update with expected_version=0.
        async with sessions() as session, session.begin():
            await session.execute(
                delete(settings).where(
                    settings.c.scope == SERVER_TIMEZONE_SCOPE,
                    settings.c.key == SERVER_TIMEZONE_KEY,
                )
            )
            await session.execute(
                insert(settings).values(
                    scope=SERVER_TIMEZONE_SCOPE,
                    key=SERVER_TIMEZONE_KEY,
                    value={"timezone": "Mars/Phobos"},
                    schema_version=1,
                    version=7,
                    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        with pytest.raises(ServerTimezoneConflict):
            await store.update_with_yaml(
                "America/New_York", expected_version=7, config_path=config_path
            )
        repaired = await store.update_with_yaml(
            "America/New_York", expected_version=0, config_path=config_path
        )
        assert repaired == ServerTimezoneRecord("America/New_York", 8)
        assert await store.get() == repaired

        # schema_version and version columns are also validated.
        async with sessions() as session, session.begin():
            await session.execute(
                text(
                    "ALTER TABLE settings DROP CONSTRAINT settings_schema_version_check"
                )
            )
            await session.execute(
                text("ALTER TABLE settings DROP CONSTRAINT settings_version_check")
            )
            await session.execute(
                delete(settings).where(
                    settings.c.scope == SERVER_TIMEZONE_SCOPE,
                    settings.c.key == SERVER_TIMEZONE_KEY,
                )
            )
            await session.execute(
                insert(settings).values(
                    scope=SERVER_TIMEZONE_SCOPE,
                    key=SERVER_TIMEZONE_KEY,
                    value={"timezone": "Asia/Seoul"},
                    schema_version=2,
                    version=5,
                    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        with pytest.raises(ServerTimezoneCorrupt) as corrupt_error:
            await store.get()
        assert corrupt_error.value.version == 5
        repaired = await store.sync_from_yaml("Asia/Seoul")
        assert repaired == ServerTimezoneRecord("Asia/Seoul", 6)
        row = await _read_settings_row(sessions)
        assert row is not None
        assert row[1] == 1
        assert row[2] == 6

        async with sessions() as session, session.begin():
            await session.execute(
                delete(settings).where(
                    settings.c.scope == SERVER_TIMEZONE_SCOPE,
                    settings.c.key == SERVER_TIMEZONE_KEY,
                )
            )
            await session.execute(
                insert(settings).values(
                    scope=SERVER_TIMEZONE_SCOPE,
                    key=SERVER_TIMEZONE_KEY,
                    value={"timezone": "Asia/Seoul"},
                    schema_version=1,
                    version=0,
                    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        with pytest.raises(ServerTimezoneCorrupt) as corrupt_error:
            await store.get()
        assert corrupt_error.value.version == 0
        repaired = await store.sync_from_yaml("Asia/Seoul")
        assert repaired == ServerTimezoneRecord("Asia/Seoul", 1)

        # Negative corrupt versions recover to version 1.
        async with sessions() as session, session.begin():
            await session.execute(
                delete(settings).where(
                    settings.c.scope == SERVER_TIMEZONE_SCOPE,
                    settings.c.key == SERVER_TIMEZONE_KEY,
                )
            )
            await session.execute(
                insert(settings).values(
                    scope=SERVER_TIMEZONE_SCOPE,
                    key=SERVER_TIMEZONE_KEY,
                    value={"timezone": "Asia/Seoul"},
                    schema_version=1,
                    version=-3,
                    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        with pytest.raises(ServerTimezoneCorrupt) as corrupt_error:
            await store.get()
        assert corrupt_error.value.version == -3
        repaired = await store.sync_from_yaml("Europe/Berlin")
        assert repaired == ServerTimezoneRecord("Europe/Berlin", 1)
        assert await store.get() == repaired
        row = await _read_settings_row(sessions)
        assert row is not None
        assert row[2] == 1

        async with sessions() as session, session.begin():
            await session.execute(
                delete(settings).where(
                    settings.c.scope == SERVER_TIMEZONE_SCOPE,
                    settings.c.key == SERVER_TIMEZONE_KEY,
                )
            )
            await session.execute(
                insert(settings).values(
                    scope=SERVER_TIMEZONE_SCOPE,
                    key=SERVER_TIMEZONE_KEY,
                    value={"timezone": "Mars/Phobos"},
                    schema_version=1,
                    version=-2,
                    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        with pytest.raises(ServerTimezoneCorrupt) as corrupt_error:
            await store.get()
        assert corrupt_error.value.version == -2
        repaired = await store.update_with_yaml(
            "America/New_York", expected_version=0, config_path=config_path
        )
        assert repaired == ServerTimezoneRecord("America/New_York", 1)
        assert await store.get() == repaired
        row = await _read_settings_row(sessions)
        assert row is not None
        assert row[2] == 1
    finally:
        await engine.dispose()


class _FailingTransaction:
    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


class _FailingSession:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def begin(self) -> _FailingTransaction:
        return _FailingTransaction()

    async def execute(self, *_args: object, **_kwargs: object) -> object:
        raise self._error

    async def commit(self) -> None:
        raise self._error

    async def rollback(self) -> None:
        return None

    async def close(self) -> None:
        return None


@pytest.mark.parametrize(
    "error",
    [
        SQLAlchemyError("database down"),
        OSError("socket closed"),
        TimeoutError(),
        ValueError("bad state"),
    ],
)
def test_postgres_store_maps_db_errors_to_unavailable(
    error: BaseException, tmp_path: Path
) -> None:
    async def run() -> None:
        factory = cast(Any, lambda: _FailingSession(error))
        store = PostgresServerTimezoneStore(factory)
        with pytest.raises(ServerTimezoneUnavailable):
            await store.get()
        with pytest.raises(ServerTimezoneUnavailable):
            await store.sync_from_yaml("Asia/Seoul")
        with pytest.raises(ServerTimezoneUnavailable):
            await store.update_with_yaml(
                "Asia/Seoul",
                expected_version=0,
                config_path=tmp_path / "missing.yaml",
            )

    asyncio.run(run())


def test_postgres_store_yaml_write_failure_rolls_back_db(
    postgres_dsn: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_exercise_yaml_write_failure(postgres_dsn, tmp_path, monkeypatch))


async def _exercise_yaml_write_failure(
    dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert await apply_migrations(dsn, Path("migrations"))
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    config_path = tmp_path / "deploy" / "config.yaml"
    _write_config(config_path, "Asia/Seoul")
    try:
        store = PostgresServerTimezoneStore(sessions)
        original = await store.sync_from_yaml("Asia/Seoul")

        real_replace = os.replace

        def fail_replace(source: object, target: object) -> None:
            if Path(cast(Any, target)) == config_path:
                raise OSError("disk full")
            real_replace(cast(Any, source), cast(Any, target))

        monkeypatch.setattr(os, "replace", fail_replace)
        with pytest.raises(OSError):
            await store.update_with_yaml(
                "Europe/Berlin", expected_version=1, config_path=config_path
            )
        assert await store.get() == original
        loaded = load_install_config(config_path)
        assert loaded.server.timezone == "Asia/Seoul"
        assert loaded.server.postgres_password == SECRET_DB_PASSWORD
        assert loaded.providers[0].api_key == SECRET_API_KEY
        assert [item.name for item in config_path.parent.iterdir()] == ["config.yaml"]
    finally:
        await engine.dispose()


def test_postgres_store_commit_failure_restores_previous_yaml(
    postgres_dsn: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asyncio.run(_exercise_commit_failure(postgres_dsn, tmp_path, monkeypatch, False))


def test_postgres_store_commit_failure_logs_when_yaml_restore_fails(
    postgres_dsn: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    asyncio.run(
        _exercise_commit_failure(
            postgres_dsn, tmp_path, monkeypatch, True, caplog=caplog
        )
    )


async def _exercise_commit_failure(
    dsn: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fail_restore: bool,
    *,
    caplog: pytest.LogCaptureFixture | None = None,
) -> None:
    assert await apply_migrations(dsn, Path("migrations"))
    engine = create_engine(dsn, pool_size=2, pool_timeout=3.0, command_timeout=3.0)
    sessions = create_sessionmaker(engine)
    config_path = tmp_path / "deploy" / "config.yaml"
    previous_config = _write_config(config_path, "Asia/Seoul")
    try:
        store = PostgresServerTimezoneStore(sessions)
        original = await store.sync_from_yaml("Asia/Seoul")

        async def failing_commit(_self: AsyncSession) -> None:
            raise SQLAlchemyError("commit failed")

        monkeypatch.setattr(AsyncSession, "commit", failing_commit)
        if fail_restore:
            real_write = server_timezone_module.write_install_config
            calls = 0

            def flaky_write(path: Path, config: InstallConfig) -> None:
                nonlocal calls
                calls += 1
                if calls == 1:
                    real_write(path, config)
                    return
                raise OSError("restore failed")

            monkeypatch.setattr(
                server_timezone_module, "write_install_config", flaky_write
            )
            assert caplog is not None
            with (
                caplog.at_level(
                    logging.ERROR, logger="pda_persistence.server_timezone"
                ),
                pytest.raises(ServerTimezoneUnavailable),
            ):
                await store.update_with_yaml(
                    "Europe/Berlin", expected_version=1, config_path=config_path
                )
            assert "server_timezone_yaml_rollback_failed" in caplog.text
            assert SECRET_API_KEY not in caplog.text
            assert SECRET_DB_PASSWORD not in caplog.text
            assert await store.get() == original
            loaded = load_install_config(config_path)
            assert loaded.server.timezone == "Europe/Berlin"
            assert loaded.server.postgres_password == SECRET_DB_PASSWORD
            assert loaded.providers[0].api_key == SECRET_API_KEY
        else:
            with pytest.raises(ServerTimezoneUnavailable):
                await store.update_with_yaml(
                    "Europe/Berlin", expected_version=1, config_path=config_path
                )
            assert await store.get() == original
            assert load_install_config(config_path) == previous_config
            if os.name != "nt":
                assert stat.S_IMODE(config_path.stat().st_mode) == 0o600
            assert [item.name for item in config_path.parent.iterdir()] == [
                "config.yaml"
            ]
    finally:
        await engine.dispose()


def test_resolver_initialize_syncs_yaml_and_handles_unavailable_db(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def run() -> None:
        config_path = tmp_path / "config.yaml"
        _write_config(config_path, "Asia/Seoul")
        store = InMemoryServerTimezoneStore()
        resolver = ServerTimezoneResolver(store, config_path)
        await resolver.initialize()
        assert resolver.initialized
        assert resolver.snapshot == ServerTimezoneSnapshot(
            "Asia/Seoul", 1, ZoneInfo("Asia/Seoul")
        )
        assert await store.get() == ServerTimezoneRecord("Asia/Seoul", 1)

        _write_config(config_path, "Europe/Berlin")
        second = ServerTimezoneResolver(store, config_path)
        await second.initialize()
        assert second.snapshot == ServerTimezoneSnapshot(
            "Europe/Berlin", 2, ZoneInfo("Europe/Berlin")
        )
        assert await store.get() == ServerTimezoneRecord("Europe/Berlin", 2)

        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="pda_persistence.server_timezone"):
            unavailable = ServerTimezoneResolver(_UnavailableStore(), config_path)
            await unavailable.initialize()
        assert unavailable.snapshot == ServerTimezoneSnapshot(
            "Europe/Berlin", 0, ZoneInfo("Europe/Berlin")
        )
        assert "server_timezone_db_sync_unavailable" in caplog.text

    asyncio.run(run())


def test_resolver_retries_pending_yaml_sync_after_db_recovery(tmp_path: Path) -> None:
    async def run() -> None:
        config_path = tmp_path / "config.yaml"
        _write_config(config_path, "Asia/Seoul")

        class _RecoveringStore(InMemoryServerTimezoneStore):
            def __init__(self, failures: int) -> None:
                super().__init__()
                self.failures = failures

            async def sync_from_yaml(self, timezone: str) -> ServerTimezoneRecord:
                if self.failures > 0:
                    self.failures -= 1
                    raise ServerTimezoneUnavailable
                return await super().sync_from_yaml(timezone)

        store = _RecoveringStore(failures=1)
        resolver = ServerTimezoneResolver(store, config_path)
        await resolver.initialize()
        assert resolver.snapshot == ServerTimezoneSnapshot(
            "Asia/Seoul", 0, ZoneInfo("Asia/Seoul")
        )
        assert store.failures == 0

        # The DB recovers with a different value; the next resolve retries the
        # pending YAML sync and aligns the DB back to the YAML timezone.
        assert await store.sync_from_yaml("Europe/Berlin") == ServerTimezoneRecord(
            "Europe/Berlin", 1
        )
        resolved = await resolver.resolve()
        assert resolved == ServerTimezoneSnapshot(
            "Asia/Seoul", 2, ZoneInfo("Asia/Seoul")
        )
        assert await store.get() == ServerTimezoneRecord("Asia/Seoul", 2)
        assert await resolver.resolve() == ServerTimezoneSnapshot(
            "Asia/Seoul", 2, ZoneInfo("Asia/Seoul")
        )

        # set_snapshot clears any pending YAML sync.
        cleared_store = _RecoveringStore(failures=1)
        cleared_resolver = ServerTimezoneResolver(cleared_store, config_path)
        await cleared_resolver.initialize()
        cleared_resolver.set_snapshot(
            ServerTimezoneSnapshot("Europe/Berlin", 7, ZoneInfo("Europe/Berlin"))
        )
        assert await cleared_store.sync_from_yaml(
            "America/New_York"
        ) == ServerTimezoneRecord("America/New_York", 1)
        resolved = await cleared_resolver.resolve()
        assert resolved == ServerTimezoneSnapshot(
            "America/New_York", 1, ZoneInfo("America/New_York")
        )
        assert await cleared_store.get() == ServerTimezoneRecord("America/New_York", 1)

    asyncio.run(run())


def test_resolver_initialize_missing_or_invalid_yaml_does_not_write_db(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def run() -> None:
        missing = tmp_path / "missing.yaml"
        store = InMemoryServerTimezoneStore()
        await store.sync_from_yaml("Asia/Seoul")
        resolver = ServerTimezoneResolver(store, missing, fallback_timezone="UTC")
        await resolver.initialize()
        assert resolver.snapshot == ServerTimezoneSnapshot(
            "Asia/Seoul", 1, ZoneInfo("Asia/Seoul")
        )
        assert await store.get() == ServerTimezoneRecord("Asia/Seoul", 1)

        empty = InMemoryServerTimezoneStore()
        fallback = ServerTimezoneResolver(empty, missing, fallback_timezone="UTC")
        await fallback.initialize()
        assert fallback.snapshot == ServerTimezoneSnapshot("UTC", 0, ZoneInfo("UTC"))
        assert await empty.get() is None

        corrupt_store = InMemoryServerTimezoneStore()
        corrupt_store.corrupt(4)
        corrupt_fallback = ServerTimezoneResolver(
            corrupt_store, missing, fallback_timezone="UTC"
        )
        await corrupt_fallback.initialize()
        assert corrupt_fallback.snapshot == ServerTimezoneSnapshot(
            "UTC", 0, ZoneInfo("UTC")
        )
        with pytest.raises(ServerTimezoneCorrupt):
            await corrupt_store.get()

        invalid = tmp_path / "invalid.yaml"
        invalid.write_text(
            "schema_version: 1\n"
            "server:\n"
            "  timezone: Mars/Phobos\n"
            f"  postgres_password: {SECRET_DB_PASSWORD}\n"
            "providers:\n"
            "  - provider_key: primary\n"
            "    endpoint: https://llm.example.test/v1\n"
            f"    api_key: {SECRET_API_KEY}\n",
            encoding="utf-8",
        )
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="pda_persistence.server_timezone"):
            invalid_resolver = ServerTimezoneResolver(
                empty, invalid, fallback_timezone="UTC"
            )
            await invalid_resolver.initialize()
        assert invalid_resolver.snapshot == ServerTimezoneSnapshot(
            "UTC", 0, ZoneInfo("UTC")
        )
        assert await empty.get() is None
        assert "server_timezone_yaml_invalid code=invalid_config" in caplog.text
        assert SECRET_API_KEY not in caplog.text
        assert SECRET_DB_PASSWORD not in caplog.text

        corrupt_yaml = tmp_path / "corrupt.yaml"
        corrupt_yaml.write_text(
            f"server: [unterminated\n# {SECRET_API_KEY}\n", encoding="utf-8"
        )
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="pda_persistence.server_timezone"):
            corrupt_resolver = ServerTimezoneResolver(
                empty, corrupt_yaml, fallback_timezone="UTC"
            )
            await corrupt_resolver.initialize()
        assert corrupt_resolver.snapshot == ServerTimezoneSnapshot(
            "UTC", 0, ZoneInfo("UTC")
        )
        assert await empty.get() is None
        assert "server_timezone_yaml_invalid code=config_corrupt" in caplog.text
        assert SECRET_API_KEY not in caplog.text

    asyncio.run(run())


def test_resolver_resolve_prefers_db_and_falls_back_to_yaml_without_writing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def run() -> None:
        config_path = tmp_path / "config.yaml"
        _write_config(config_path, "Europe/Berlin")
        store = InMemoryServerTimezoneStore()
        await store.sync_from_yaml("Asia/Seoul")
        resolver = ServerTimezoneResolver(store, config_path, fallback_timezone="UTC")
        await resolver.resolve()
        assert resolver.snapshot == ServerTimezoneSnapshot(
            "Asia/Seoul", 1, ZoneInfo("Asia/Seoul")
        )
        assert await store.get() == ServerTimezoneRecord("Asia/Seoul", 1)
        assert load_install_config(config_path).server.timezone == "Europe/Berlin"

        empty = InMemoryServerTimezoneStore()
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="pda_persistence.server_timezone"):
            missing_resolver = ServerTimezoneResolver(empty, config_path)
            await missing_resolver.resolve()
        assert missing_resolver.snapshot == ServerTimezoneSnapshot(
            "Europe/Berlin", 0, ZoneInfo("Europe/Berlin")
        )
        assert await empty.get() is None
        assert "server_timezone_db_missing" in caplog.text

        corrupt_store = InMemoryServerTimezoneStore()
        corrupt_store.corrupt(5)
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="pda_persistence.server_timezone"):
            corrupt_resolver = ServerTimezoneResolver(corrupt_store, config_path)
            await corrupt_resolver.resolve()
        assert corrupt_resolver.snapshot == ServerTimezoneSnapshot(
            "Europe/Berlin", 0, ZoneInfo("Europe/Berlin")
        )
        assert "server_timezone_db_corrupt version=5" in caplog.text
        with pytest.raises(ServerTimezoneCorrupt):
            await corrupt_store.get()

        fallback = ServerTimezoneResolver(
            empty, tmp_path / "missing.yaml", fallback_timezone="UTC"
        )
        await fallback.resolve()
        assert fallback.snapshot == ServerTimezoneSnapshot("UTC", 0, ZoneInfo("UTC"))

        with pytest.raises(ServerTimezoneUnavailable):
            await ServerTimezoneResolver(_UnavailableStore(), config_path).resolve()

    asyncio.run(run())
