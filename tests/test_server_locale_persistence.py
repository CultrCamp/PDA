"""Server locale persistence, resolver, YAML coordination, and i18n tests."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import stat
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self, cast

import pytest
import yaml
from pydantic import ValidationError
from sqlalchemy import delete, insert, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from pda_persistence import server_locale as server_locale_module
from pda_persistence.alembic_runner import apply_migrations
from pda_persistence.db import create_engine, create_sessionmaker
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.i18n import (
    SERVER_MESSAGES,
    SUPPORTED_LOCALE_LABELS,
    resolve_accept_language,
    resolve_browser_locale,
    translate_server_message,
)
from pda_persistence.install_config import (
    InstallConfig,
    InstallConfigError,
    InstallProviderConfig,
    load_install_config,
    write_install_config,
)
from pda_persistence.schema import settings
from pda_persistence.server_locale import (
    SERVER_LOCALE_KEY,
    SERVER_LOCALE_SCOPE,
    SUPPORTED_LOCALES,
    InMemoryServerLocaleStore,
    PostgresServerLocaleStore,
    ServerLocaleConflict,
    ServerLocaleCorrupt,
    ServerLocaleRecord,
    ServerLocaleResolver,
    ServerLocaleSnapshot,
    ServerLocaleUnavailable,
    validate_locale,
)

SECRET_API_KEY = "sk-locale-secret-never-log"
SECRET_DB_PASSWORD = "db-locale-secret-never-log"


class _UnusedStore:
    async def get(self):
        raise NotImplementedError

    async def sync_from_yaml(self, locale: str):
        raise NotImplementedError

    async def update_with_yaml(
        self,
        locale: str,
        *,
        expected_version: int,
        config_path: Path,
        now: datetime | None = None,
    ):
        raise NotImplementedError


class _UnavailableStore:
    async def get(self) -> ServerLocaleRecord | None:
        raise ServerLocaleUnavailable

    async def sync_from_yaml(self, locale: str) -> ServerLocaleRecord:
        raise ServerLocaleUnavailable

    async def update_with_yaml(
        self,
        locale: str,
        *,
        expected_version: int,
        config_path: Path,
        now: datetime | None = None,
    ) -> ServerLocaleRecord:
        raise ServerLocaleUnavailable


def _config(locale: str = "ko", timezone: str = "Asia/Seoul") -> InstallConfig:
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
            locale=locale,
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


def _write_config(
    path: Path, locale: str = "ko", timezone: str = "Asia/Seoul"
) -> InstallConfig:
    config = _config(locale, timezone)
    write_install_config(path, config)
    return config


def _legacy_server_dict(**overrides: object) -> dict[str, object]:
    server: dict[str, object] = {
        "postgres_host": "db.example.test",
        "postgres_port": 5432,
        "postgres_database": "pda",
        "postgres_username": "owner",
        "postgres_password": SECRET_DB_PASSWORD,
        "origin": "https://companion.example.test",
        "timezone": "Asia/Seoul",
    }
    server.update(overrides)
    return server


def _write_legacy_config(path: Path, **overrides: object) -> None:
    path.write_text(
        yaml.safe_dump(
            {"schema_version": 1, "server": _legacy_server_dict(**overrides)},
            sort_keys=False,
        ),
        encoding="utf-8",
    )


def test_validate_locale_accepts_supported_values_and_trims_whitespace() -> None:
    for locale in SUPPORTED_LOCALES:
        assert validate_locale(locale) == locale
        assert validate_locale(f"  {locale}  ") == locale


@pytest.mark.parametrize(
    "value",
    [
        "",
        "   ",
        "fr",
        "de-DE",
        "ko-KR",
        "zh",
        "zh-Hans",
        "zh-TW-u-nu-hanidec",
        "ja-JP",
        "en-US",
        "KO",
        "zh-cn",
        "ko\nja",
    ],
)
def test_validate_locale_rejects_unsupported_values(value: str) -> None:
    with pytest.raises(ValueError, match="locale must be one of the supported locales"):
        validate_locale(value)


def test_server_env_config_locale_defaults_and_validation() -> None:
    base: dict[str, object] = {
        "postgres_host": "db.example.test",
        "postgres_port": 5432,
        "postgres_database": "pda",
        "postgres_username": "owner",
        "postgres_password": SECRET_DB_PASSWORD,
        "origin": "https://companion.example.test",
        "timezone": "Asia/Seoul",
    }
    default = ServerEnvConfig.model_validate(base)
    assert default.locale == "ko"
    assert ServerEnvConfig.model_validate({**base, "locale": " ja "}).locale == "ja"
    assert ServerEnvConfig.model_validate({**base, "locale": "zh-TW"}).locale == "zh-TW"

    with pytest.raises(ValidationError):
        ServerEnvConfig.model_validate({**base, "locale": "fr"})


def test_install_yaml_missing_locale_defaults_to_korean(tmp_path: Path) -> None:
    path = tmp_path / "legacy.yaml"
    _write_legacy_config(path)
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert "locale" not in raw["server"]

    loaded = load_install_config(path)
    assert loaded.server.locale == "ko"

    round_trip = tmp_path / "round-trip.yaml"
    write_install_config(round_trip, loaded)
    rewritten = yaml.safe_load(round_trip.read_text(encoding="utf-8"))
    assert rewritten["server"]["locale"] == "ko"
    assert load_install_config(round_trip) == loaded


def test_install_yaml_unsupported_locale_fails_validation(tmp_path: Path) -> None:
    path = tmp_path / "invalid.yaml"
    _write_legacy_config(path, locale="fr")

    with pytest.raises(InstallConfigError) as error:
        load_install_config(path)
    assert error.value.code == "invalid_config"
    fields = {item["field"] for item in error.value.fields}
    assert "server.locale" in fields
    assert SECRET_DB_PASSWORD not in str(error.value)
    assert SECRET_DB_PASSWORD not in str(error.value.fields)


def test_resolver_requires_initialized_snapshot() -> None:
    resolver = ServerLocaleResolver(
        _UnusedStore(), Path("unused.yaml"), fallback_locale="en"
    )
    assert resolver.initialized is False
    with pytest.raises(RuntimeError):
        _ = resolver.snapshot
    with pytest.raises(RuntimeError):
        _ = resolver.locale


def test_resolver_set_and_update_snapshot_validate_locale_and_version() -> None:
    resolver = ServerLocaleResolver(_UnusedStore(), Path("unused.yaml"))
    assert resolver.initialized is False

    with pytest.raises(ValueError):
        resolver.set_snapshot(ServerLocaleSnapshot("fr", 0))
    with pytest.raises(ValueError):
        resolver.set_snapshot(ServerLocaleSnapshot("ko", -1))
    with pytest.raises(ValueError):
        resolver.set_snapshot(ServerLocaleSnapshot("ko", True))  # type: ignore[arg-type]
    assert resolver.initialized is False

    resolver.set_snapshot(ServerLocaleSnapshot(" ja ", 0))
    assert resolver.initialized is True
    assert resolver.snapshot == ServerLocaleSnapshot("ja", 0)
    assert resolver.locale == "ja"

    updated = resolver.update_snapshot(ServerLocaleRecord("zh-TW", 4))
    assert updated == ServerLocaleSnapshot("zh-TW", 4)
    assert resolver.snapshot == ServerLocaleSnapshot("zh-TW", 4)
    assert resolver.locale == "zh-TW"

    assert resolver.update_snapshot(
        ServerLocaleSnapshot("en", 5)
    ) == ServerLocaleSnapshot("en", 5)
    assert resolver.locale == "en"

    assert resolver.update_snapshot(" ko ", 6) == ServerLocaleSnapshot("ko", 6)
    assert resolver.locale == "ko"
    with pytest.raises(ValueError):
        resolver.update_snapshot("ja")


def test_in_memory_store_contract(tmp_path: Path) -> None:
    asyncio.run(_exercise_in_memory_store(tmp_path))


async def _exercise_in_memory_store(tmp_path: Path) -> None:
    store = InMemoryServerLocaleStore()
    config_path = tmp_path / "config.yaml"
    _write_config(config_path, "ko")
    assert await store.get() is None

    assert await store.sync_from_yaml(" ko ") == ServerLocaleRecord("ko", 1)
    assert await store.sync_from_yaml("ko") == ServerLocaleRecord("ko", 1)
    assert await store.sync_from_yaml("ja") == ServerLocaleRecord("ja", 2)
    with pytest.raises(ValueError):
        await store.sync_from_yaml("fr")

    record = await store.update_with_yaml(
        "zh-TW",
        expected_version=2,
        config_path=config_path,
        now=datetime(2026, 12, 26, 1, 2, 3, tzinfo=UTC),
    )
    assert record == ServerLocaleRecord("zh-TW", 3)
    assert await store.get() == record
    loaded = load_install_config(config_path)
    assert loaded.server.locale == "zh-TW"
    assert loaded.server.timezone == "Asia/Seoul"
    assert loaded.server.postgres_password == SECRET_DB_PASSWORD
    assert loaded.providers[0].api_key == SECRET_API_KEY
    if os.name != "nt":
        assert stat.S_IMODE(config_path.stat().st_mode) == 0o600

    with pytest.raises(ServerLocaleConflict) as conflict:
        await store.update_with_yaml("ko", expected_version=2, config_path=config_path)
    assert conflict.value.current_version == 3
    assert conflict.value.current_locale == "zh-TW"
    assert await store.get() == record
    assert load_install_config(config_path).server.locale == "zh-TW"

    with pytest.raises(ValueError):
        await store.update_with_yaml(
            "ko",
            expected_version=3,
            config_path=config_path,
            now=datetime(2026, 1, 1, 0, 0),
        )
    with pytest.raises(ValueError):
        await store.update_with_yaml("fr", expected_version=3, config_path=config_path)
    assert await store.get() == record
    assert load_install_config(config_path).server.locale == "zh-TW"

    store.corrupt(7)
    with pytest.raises(ServerLocaleCorrupt) as corrupt_error:
        await store.get()
    assert corrupt_error.value.version == 7
    with pytest.raises(ServerLocaleConflict) as corrupt_conflict:
        await store.update_with_yaml("ko", expected_version=7, config_path=config_path)
    assert corrupt_conflict.value.current_version == 0
    assert corrupt_conflict.value.current_locale == "ko"
    repaired = await store.update_with_yaml(
        "ko", expected_version=0, config_path=config_path
    )
    assert repaired == ServerLocaleRecord("ko", 8)
    assert await store.get() == repaired

    store.corrupt(-5)
    assert await store.sync_from_yaml("en") == ServerLocaleRecord("en", 1)
    store.corrupt(-3)
    assert await store.update_with_yaml(
        "ja", expected_version=0, config_path=config_path
    ) == ServerLocaleRecord("ja", 1)


def test_in_memory_store_preserves_state_when_yaml_write_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> None:
        store = InMemoryServerLocaleStore()
        config_path = tmp_path / "config.yaml"
        _write_config(config_path, "ko")
        original = await store.sync_from_yaml("ko")

        def fail_write(_path: Path, _config: InstallConfig) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(server_locale_module, "write_install_config", fail_write)
        with pytest.raises(OSError):
            await store.update_with_yaml(
                "ja", expected_version=1, config_path=config_path
            )
        assert await store.get() == original
        assert load_install_config(config_path).server.locale == "ko"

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
                    settings.c.scope == SERVER_LOCALE_SCOPE,
                    settings.c.key == SERVER_LOCALE_KEY,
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
    previous_config = _write_config(config_path, "ko")
    try:
        store = PostgresServerLocaleStore(sessions)
        assert await store.get() is None

        first = await store.sync_from_yaml(" ko ")
        assert first == ServerLocaleRecord("ko", 1)
        assert await store.get() == first
        row = await _read_settings_row(sessions)
        assert row is not None
        assert row[0] == {"locale": "ko"}
        assert row[1] == 1
        assert row[2] == 1
        updated_at = row[3]

        await asyncio.sleep(0.05)
        again = await store.sync_from_yaml("ko")
        assert again == first
        unchanged = await _read_settings_row(sessions)
        assert unchanged is not None
        assert unchanged[2] == 1
        assert unchanged[3] == updated_at

        changed = await store.sync_from_yaml("ja")
        assert changed == ServerLocaleRecord("ja", 2)

        timestamp = datetime(2026, 12, 26, 1, 2, 3, tzinfo=UTC)
        updated = await store.update_with_yaml(
            "zh-CN",
            expected_version=2,
            config_path=config_path,
            now=timestamp,
        )
        assert updated == ServerLocaleRecord("zh-CN", 3)
        assert await store.get() == updated
        row = await _read_settings_row(sessions)
        assert row is not None
        assert row[0] == {"locale": "zh-CN"}
        assert row[1] == 1
        assert row[2] == 3
        assert row[3] == timestamp

        loaded = load_install_config(config_path)
        assert loaded.server.locale == "zh-CN"
        assert loaded.server.timezone == previous_config.server.timezone
        assert loaded.server.postgres_password == SECRET_DB_PASSWORD
        assert loaded.server.postgres_host == previous_config.server.postgres_host
        assert loaded.server.origin == previous_config.server.origin
        assert loaded.providers == previous_config.providers
        assert loaded.providers[0].api_key == SECRET_API_KEY
        if os.name != "nt":
            assert stat.S_IMODE(config_path.stat().st_mode) == 0o600

        with pytest.raises(ServerLocaleConflict) as conflict:
            await store.update_with_yaml(
                "ko", expected_version=2, config_path=config_path
            )
        assert conflict.value.current_version == 3
        assert conflict.value.current_locale == "zh-CN"
        assert await store.get() == updated
        assert load_install_config(config_path).server.locale == "zh-CN"

        with pytest.raises(ValueError):
            await store.update_with_yaml(
                "fr", expected_version=3, config_path=config_path
            )
        with pytest.raises(ValueError):
            await store.update_with_yaml(
                "ko",
                expected_version=3,
                config_path=config_path,
                now=datetime(2026, 1, 1, 0, 0),
            )
        assert await store.get() == updated
        assert load_install_config(config_path).server.locale == "zh-CN"

        missing = tmp_path / "missing.yaml"
        with pytest.raises(InstallConfigError) as missing_error:
            await store.update_with_yaml("ko", expected_version=3, config_path=missing)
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
    _write_config(config_path, "ko")
    corrupt_values: list[object] = [
        "not-a-dict",
        "{broken json",
        {"locale": "fr"},
        {"locale": " ko "},
        {"locale": 123},
        {"locale": "ko", "extra": True},
        {},
        ["ko"],
    ]
    try:
        store = PostgresServerLocaleStore(sessions)
        async with sessions() as session, session.begin():
            await session.execute(
                insert(settings).values(
                    scope=SERVER_LOCALE_SCOPE,
                    key=SERVER_LOCALE_KEY,
                    value=json.dumps({"locale": "ja"}),
                    schema_version=1,
                    version=4,
                    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        assert await store.get() == ServerLocaleRecord("ja", 4)

        for corrupt_value in corrupt_values:
            async with sessions() as session, session.begin():
                await session.execute(
                    delete(settings).where(
                        settings.c.scope == SERVER_LOCALE_SCOPE,
                        settings.c.key == SERVER_LOCALE_KEY,
                    )
                )
                await session.execute(
                    insert(settings).values(
                        scope=SERVER_LOCALE_SCOPE,
                        key=SERVER_LOCALE_KEY,
                        value=corrupt_value,
                        schema_version=1,
                        version=7,
                        updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                    )
                )
            with pytest.raises(ServerLocaleCorrupt) as corrupt_error:
                await store.get()
            assert corrupt_error.value.version == 7
            repaired = await store.sync_from_yaml("ko")
            assert repaired == ServerLocaleRecord("ko", 8)
            assert await store.get() == repaired

        # A corrupt row still allows an update with expected_version=0.
        async with sessions() as session, session.begin():
            await session.execute(
                delete(settings).where(
                    settings.c.scope == SERVER_LOCALE_SCOPE,
                    settings.c.key == SERVER_LOCALE_KEY,
                )
            )
            await session.execute(
                insert(settings).values(
                    scope=SERVER_LOCALE_SCOPE,
                    key=SERVER_LOCALE_KEY,
                    value={"locale": "fr"},
                    schema_version=1,
                    version=7,
                    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        with pytest.raises(ServerLocaleConflict) as corrupt_conflict:
            await store.update_with_yaml(
                "ja", expected_version=7, config_path=config_path
            )
        assert corrupt_conflict.value.current_version == 0
        assert corrupt_conflict.value.current_locale == "ko"
        repaired = await store.update_with_yaml(
            "ja", expected_version=0, config_path=config_path
        )
        assert repaired == ServerLocaleRecord("ja", 8)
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
                    settings.c.scope == SERVER_LOCALE_SCOPE,
                    settings.c.key == SERVER_LOCALE_KEY,
                )
            )
            await session.execute(
                insert(settings).values(
                    scope=SERVER_LOCALE_SCOPE,
                    key=SERVER_LOCALE_KEY,
                    value={"locale": "ko"},
                    schema_version=2,
                    version=5,
                    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        with pytest.raises(ServerLocaleCorrupt) as corrupt_error:
            await store.get()
        assert corrupt_error.value.version == 5
        repaired = await store.sync_from_yaml("ko")
        assert repaired == ServerLocaleRecord("ko", 6)
        row = await _read_settings_row(sessions)
        assert row is not None
        assert row[1] == 1
        assert row[2] == 6

        async with sessions() as session, session.begin():
            await session.execute(
                delete(settings).where(
                    settings.c.scope == SERVER_LOCALE_SCOPE,
                    settings.c.key == SERVER_LOCALE_KEY,
                )
            )
            await session.execute(
                insert(settings).values(
                    scope=SERVER_LOCALE_SCOPE,
                    key=SERVER_LOCALE_KEY,
                    value={"locale": "ko"},
                    schema_version=1,
                    version=0,
                    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        with pytest.raises(ServerLocaleCorrupt) as corrupt_error:
            await store.get()
        assert corrupt_error.value.version == 0
        repaired = await store.sync_from_yaml("ko")
        assert repaired == ServerLocaleRecord("ko", 1)

        # Negative corrupt versions recover to version 1.
        async with sessions() as session, session.begin():
            await session.execute(
                delete(settings).where(
                    settings.c.scope == SERVER_LOCALE_SCOPE,
                    settings.c.key == SERVER_LOCALE_KEY,
                )
            )
            await session.execute(
                insert(settings).values(
                    scope=SERVER_LOCALE_SCOPE,
                    key=SERVER_LOCALE_KEY,
                    value={"locale": "ko"},
                    schema_version=1,
                    version=-3,
                    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        with pytest.raises(ServerLocaleCorrupt) as corrupt_error:
            await store.get()
        assert corrupt_error.value.version == -3
        repaired = await store.sync_from_yaml("ja")
        assert repaired == ServerLocaleRecord("ja", 1)
        assert await store.get() == repaired
        row = await _read_settings_row(sessions)
        assert row is not None
        assert row[2] == 1

        async with sessions() as session, session.begin():
            await session.execute(
                delete(settings).where(
                    settings.c.scope == SERVER_LOCALE_SCOPE,
                    settings.c.key == SERVER_LOCALE_KEY,
                )
            )
            await session.execute(
                insert(settings).values(
                    scope=SERVER_LOCALE_SCOPE,
                    key=SERVER_LOCALE_KEY,
                    value={"locale": "fr"},
                    schema_version=1,
                    version=-2,
                    updated_at=datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
        with pytest.raises(ServerLocaleCorrupt) as corrupt_error:
            await store.get()
        assert corrupt_error.value.version == -2
        repaired = await store.update_with_yaml(
            "en", expected_version=0, config_path=config_path
        )
        assert repaired == ServerLocaleRecord("en", 1)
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
        store = PostgresServerLocaleStore(factory)
        with pytest.raises(ServerLocaleUnavailable):
            await store.get()
        with pytest.raises(ServerLocaleUnavailable):
            await store.sync_from_yaml("ko")
        with pytest.raises(ServerLocaleUnavailable):
            await store.update_with_yaml(
                "ko",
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
    _write_config(config_path, "ko")
    try:
        store = PostgresServerLocaleStore(sessions)
        original = await store.sync_from_yaml("ko")

        real_replace = os.replace

        def fail_replace(source: object, target: object) -> None:
            if Path(cast(Any, target)) == config_path:
                raise OSError("disk full")
            real_replace(cast(Any, source), cast(Any, target))

        monkeypatch.setattr(os, "replace", fail_replace)
        with pytest.raises(OSError):
            await store.update_with_yaml(
                "ja", expected_version=1, config_path=config_path
            )
        assert await store.get() == original
        loaded = load_install_config(config_path)
        assert loaded.server.locale == "ko"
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
    previous_config = _write_config(config_path, "ko")
    try:
        store = PostgresServerLocaleStore(sessions)
        original = await store.sync_from_yaml("ko")

        async def failing_commit(_self: AsyncSession) -> None:
            raise SQLAlchemyError("commit failed")

        monkeypatch.setattr(AsyncSession, "commit", failing_commit)
        if fail_restore:
            real_write = server_locale_module.write_install_config
            calls = 0

            def flaky_write(path: Path, config: InstallConfig) -> None:
                nonlocal calls
                calls += 1
                if calls == 1:
                    real_write(path, config)
                    return
                raise OSError("restore failed")

            monkeypatch.setattr(
                server_locale_module, "write_install_config", flaky_write
            )
            assert caplog is not None
            with (
                caplog.at_level(logging.ERROR, logger="pda_persistence.server_locale"),
                pytest.raises(ServerLocaleUnavailable),
            ):
                await store.update_with_yaml(
                    "ja", expected_version=1, config_path=config_path
                )
            assert "server_locale_yaml_rollback_failed" in caplog.text
            assert SECRET_API_KEY not in caplog.text
            assert SECRET_DB_PASSWORD not in caplog.text
            assert await store.get() == original
            loaded = load_install_config(config_path)
            assert loaded.server.locale == "ja"
            assert loaded.server.postgres_password == SECRET_DB_PASSWORD
            assert loaded.providers[0].api_key == SECRET_API_KEY
        else:
            with pytest.raises(ServerLocaleUnavailable):
                await store.update_with_yaml(
                    "ja", expected_version=1, config_path=config_path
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
        _write_config(config_path, "ko")
        store = InMemoryServerLocaleStore()
        resolver = ServerLocaleResolver(store, config_path)
        await resolver.initialize()
        assert resolver.initialized
        assert resolver.snapshot == ServerLocaleSnapshot("ko", 1)
        assert resolver.locale == "ko"
        assert await store.get() == ServerLocaleRecord("ko", 1)

        _write_config(config_path, "ja")
        second = ServerLocaleResolver(store, config_path)
        await second.initialize()
        assert second.snapshot == ServerLocaleSnapshot("ja", 2)
        assert await store.get() == ServerLocaleRecord("ja", 2)

        legacy = tmp_path / "legacy.yaml"
        _write_legacy_config(legacy)
        third = ServerLocaleResolver(store, legacy)
        await third.initialize()
        assert third.snapshot == ServerLocaleSnapshot("ko", 3)
        assert await store.get() == ServerLocaleRecord("ko", 3)

        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="pda_persistence.server_locale"):
            unavailable = ServerLocaleResolver(_UnavailableStore(), config_path)
            await unavailable.initialize()
        assert unavailable.snapshot == ServerLocaleSnapshot("ja", 0)
        assert "server_locale_db_sync_unavailable" in caplog.text

    asyncio.run(run())


def test_resolver_retries_pending_yaml_sync_after_db_recovery(tmp_path: Path) -> None:
    async def run() -> None:
        config_path = tmp_path / "config.yaml"
        _write_config(config_path, "ko")

        class _RecoveringStore(InMemoryServerLocaleStore):
            def __init__(self, failures: int) -> None:
                super().__init__()
                self.failures = failures

            async def sync_from_yaml(self, locale: str) -> ServerLocaleRecord:
                if self.failures > 0:
                    self.failures -= 1
                    raise ServerLocaleUnavailable
                return await super().sync_from_yaml(locale)

        store = _RecoveringStore(failures=1)
        resolver = ServerLocaleResolver(store, config_path)
        await resolver.initialize()
        assert resolver.snapshot == ServerLocaleSnapshot("ko", 0)
        assert store.failures == 0

        # The DB recovers with a different value; the next resolve retries the
        # pending YAML sync and aligns the DB back to the YAML locale.
        assert await store.sync_from_yaml("ja") == ServerLocaleRecord("ja", 1)
        resolved = await resolver.resolve()
        assert resolved == ServerLocaleSnapshot("ko", 2)
        assert await store.get() == ServerLocaleRecord("ko", 2)
        assert await resolver.resolve() == ServerLocaleSnapshot("ko", 2)

        # set_snapshot clears any pending YAML sync.
        cleared_store = _RecoveringStore(failures=1)
        cleared_resolver = ServerLocaleResolver(cleared_store, config_path)
        await cleared_resolver.initialize()
        cleared_resolver.set_snapshot(ServerLocaleSnapshot("ja", 7))
        assert await cleared_store.sync_from_yaml("en") == ServerLocaleRecord("en", 1)
        resolved = await cleared_resolver.resolve()
        assert resolved == ServerLocaleSnapshot("en", 1)
        assert await cleared_store.get() == ServerLocaleRecord("en", 1)

    asyncio.run(run())


def test_resolver_initialize_missing_or_invalid_yaml_does_not_write_db(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def run() -> None:
        missing = tmp_path / "missing.yaml"
        store = InMemoryServerLocaleStore()
        await store.sync_from_yaml("ja")
        resolver = ServerLocaleResolver(store, missing, fallback_locale="en")
        await resolver.initialize()
        assert resolver.snapshot == ServerLocaleSnapshot("ja", 1)
        assert await store.get() == ServerLocaleRecord("ja", 1)

        empty = InMemoryServerLocaleStore()
        fallback = ServerLocaleResolver(empty, missing, fallback_locale="en")
        await fallback.initialize()
        assert fallback.snapshot == ServerLocaleSnapshot("en", 0)
        assert await empty.get() is None

        corrupt_store = InMemoryServerLocaleStore()
        corrupt_store.corrupt(4)
        corrupt_fallback = ServerLocaleResolver(
            corrupt_store, missing, fallback_locale="en"
        )
        await corrupt_fallback.initialize()
        assert corrupt_fallback.snapshot == ServerLocaleSnapshot("en", 0)
        with pytest.raises(ServerLocaleCorrupt):
            await corrupt_store.get()

        invalid = tmp_path / "invalid.yaml"
        _write_legacy_config(invalid, locale="fr")
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="pda_persistence.server_locale"):
            invalid_resolver = ServerLocaleResolver(
                empty, invalid, fallback_locale="en"
            )
            await invalid_resolver.initialize()
        assert invalid_resolver.snapshot == ServerLocaleSnapshot("en", 0)
        assert await empty.get() is None
        assert "server_locale_yaml_invalid code=invalid_config" in caplog.text
        assert SECRET_API_KEY not in caplog.text
        assert SECRET_DB_PASSWORD not in caplog.text

        corrupt_yaml = tmp_path / "corrupt.yaml"
        corrupt_yaml.write_text(
            f"server: [unterminated\n# {SECRET_API_KEY}\n", encoding="utf-8"
        )
        caplog.clear()
        with caplog.at_level(logging.ERROR, logger="pda_persistence.server_locale"):
            corrupt_resolver = ServerLocaleResolver(
                empty, corrupt_yaml, fallback_locale="en"
            )
            await corrupt_resolver.initialize()
        assert corrupt_resolver.snapshot == ServerLocaleSnapshot("en", 0)
        assert await empty.get() is None
        assert "server_locale_yaml_invalid code=config_corrupt" in caplog.text
        assert SECRET_API_KEY not in caplog.text

    asyncio.run(run())


def test_resolver_resolve_prefers_db_and_falls_back_to_yaml_without_writing(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    async def run() -> None:
        config_path = tmp_path / "config.yaml"
        _write_config(config_path, "ja")
        store = InMemoryServerLocaleStore()
        await store.sync_from_yaml("ko")
        resolver = ServerLocaleResolver(store, config_path, fallback_locale="en")
        await resolver.resolve()
        assert resolver.snapshot == ServerLocaleSnapshot("ko", 1)
        assert await store.get() == ServerLocaleRecord("ko", 1)
        assert load_install_config(config_path).server.locale == "ja"

        empty = InMemoryServerLocaleStore()
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="pda_persistence.server_locale"):
            missing_resolver = ServerLocaleResolver(empty, config_path)
            await missing_resolver.resolve()
        assert missing_resolver.snapshot == ServerLocaleSnapshot("ja", 0)
        assert await empty.get() is None
        assert "server_locale_db_missing" in caplog.text

        corrupt_store = InMemoryServerLocaleStore()
        corrupt_store.corrupt(5)
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="pda_persistence.server_locale"):
            corrupt_resolver = ServerLocaleResolver(corrupt_store, config_path)
            await corrupt_resolver.resolve()
        assert corrupt_resolver.snapshot == ServerLocaleSnapshot("ja", 0)
        assert "server_locale_db_corrupt version=5" in caplog.text
        with pytest.raises(ServerLocaleCorrupt):
            await corrupt_store.get()

        fallback = ServerLocaleResolver(
            empty, tmp_path / "missing.yaml", fallback_locale="en"
        )
        await fallback.resolve()
        assert fallback.snapshot == ServerLocaleSnapshot("en", 0)

        with pytest.raises(ServerLocaleUnavailable):
            await ServerLocaleResolver(_UnavailableStore(), config_path).resolve()

    asyncio.run(run())


def test_atomic_update_failures_preserve_yaml_db_and_resolver_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def run() -> None:
        config_path = tmp_path / "config.yaml"
        _write_config(config_path, "ko")
        store = InMemoryServerLocaleStore()
        resolver = ServerLocaleResolver(store, config_path)
        await resolver.initialize()
        initial_snapshot = resolver.snapshot
        initial_record = await store.get()
        assert initial_snapshot == ServerLocaleSnapshot("ko", 1)
        assert initial_record == ServerLocaleRecord("ko", 1)

        with pytest.raises(ServerLocaleConflict) as conflict:
            await store.update_with_yaml(
                "ja", expected_version=0, config_path=config_path
            )
        assert conflict.value.current_version == 1
        assert conflict.value.current_locale == "ko"
        assert await store.get() == initial_record
        assert load_install_config(config_path).server.locale == "ko"
        assert resolver.snapshot == initial_snapshot

        def fail_write(_path: Path, _config: InstallConfig) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(server_locale_module, "write_install_config", fail_write)
        with pytest.raises(OSError):
            await store.update_with_yaml(
                "ja", expected_version=1, config_path=config_path
            )
        assert await store.get() == initial_record
        assert load_install_config(config_path).server.locale == "ko"
        assert resolver.snapshot == initial_snapshot

        monkeypatch.undo()
        record = await store.update_with_yaml(
            "ja", expected_version=1, config_path=config_path
        )
        resolver.update_snapshot(record)
        assert record == ServerLocaleRecord("ja", 2)
        assert resolver.snapshot == ServerLocaleSnapshot("ja", 2)
        loaded = load_install_config(config_path)
        assert loaded.server.locale == "ja"
        assert loaded.server.postgres_password == SECRET_DB_PASSWORD
        assert loaded.providers[0].api_key == SECRET_API_KEY

    asyncio.run(run())


@pytest.mark.parametrize(
    ("candidates", "expected"),
    [
        (["zh-Hant"], "zh-TW"),
        (["zh-Hant-TW"], "zh-TW"),
        (["zh-TW"], "zh-TW"),
        (["zh-HK"], "zh-TW"),
        (["zh-MO"], "zh-TW"),
        (["zh-Hans"], "zh-CN"),
        (["zh-CN"], "zh-CN"),
        (["zh-SG"], "zh-CN"),
        (["zh"], "zh-CN"),
        (["ja"], "ja"),
        (["ja-JP"], "ja"),
        (["en"], "en"),
        (["en-US"], "en"),
        (["ko"], "ko"),
        (["ko-KR"], "ko"),
        (["fr-FR"], "ko"),
        ([], "ko"),
        ([""], "ko"),
        (["fr-FR", "ja-JP"], "ja"),
        (["zh-Hant", "ja-JP"], "zh-TW"),
        (["zh_Hant_TW"], "zh-TW"),
        (["ZH-tw"], "zh-TW"),
        (["zh_hans_cn"], "zh-CN"),
        (["JA-jp"], "ja"),
        (["EN-us"], "en"),
        (["KO-kr"], "ko"),
        (["zh-Hant", "zh-CN"], "zh-TW"),
        (["zh-Hans", "zh-Hant"], "zh-CN"),
    ],
)
def test_resolve_browser_locale(candidates: list[str], expected: str) -> None:
    assert resolve_browser_locale(candidates) == expected


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, "ko"),
        ("", "ko"),
        ("   ", "ko"),
        ("ja-JP,en-US;q=0.9,ko;q=0.8", "ja"),
        ("fr-FR,en-US;q=0.8,ja;q=0.9", "ja"),
        ("en-US;q=0.5,ja-JP;q=0.5", "en"),
        ("ja-JP;q=0,en-US;q=0.5", "en"),
        ("ko-KR;q=0", "ko"),
        ("zh-Hant-TW;q=0.8,zh-CN;q=0.9", "zh-CN"),
        ("fr-FR;q=1.0,de;q=0.9,ja;q=0.1", "ja"),
        ("*;q=1.0,ja;q=0.5", "ja"),
        (" en-US ; q=0.8 , ja ; q=0.9 ", "ja"),
        ("ja;q=0.0,en;q=0.0", "ko"),
        ("zh-Hant;q=0.7,zh-CN;q=0.7", "zh-TW"),
        ("ja;q=abc,en;q=0.5", "en"),
        ("en;q=2.0,ja;q=0.5", "en"),
        ("en;q=-0.5,ja;q=0.5", "ja"),
        ("zh;q=0.9,zh-Hant;q=0.8", "zh-CN"),
        ("zh-Hant;q=0.7,en;q=0.9,zh-CN;q=0.8", "en"),
        ("ZH-HANT;q=0.8", "zh-TW"),
        ("zh_TW;q=0.8", "zh-TW"),
    ],
)
def test_resolve_accept_language(header: str | None, expected: str) -> None:
    assert resolve_accept_language(header) == expected


def test_server_messages_catalog_parity() -> None:
    assert set(SERVER_MESSAGES) == set(SUPPORTED_LOCALES)
    assert set(SUPPORTED_LOCALE_LABELS) == set(SUPPORTED_LOCALES)
    assert all(label.strip() for label in SUPPORTED_LOCALE_LABELS.values())

    base_keys = set(SERVER_MESSAGES["ko"])
    required_keys = {
        "invalid_locale",
        "server_locale_conflict",
        "server_locale_unavailable",
        "server_locale_yaml_missing",
        "server_locale_yaml_invalid",
        "server_locale_write_failed",
        "unsupported_schema_version",
        "server_locale_invalid_payload",
    }
    assert required_keys <= base_keys

    placeholder_pattern = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")

    def placeholders(text: str) -> set[str]:
        return set(placeholder_pattern.findall(text))

    base_placeholders = {
        key: placeholders(value) for key, value in SERVER_MESSAGES["ko"].items()
    }
    assert base_placeholders["server_locale_conflict_detail"] == {"current_locale"}

    for locale, catalog in SERVER_MESSAGES.items():
        assert set(catalog) == base_keys, locale
        for key, value in catalog.items():
            assert isinstance(value, str) and value.strip(), (locale, key)
            assert placeholders(value) == base_placeholders[key], (locale, key)


def test_translate_server_message_defaults_fallbacks_and_interpolation() -> None:
    assert (
        translate_server_message("invalid_locale")
        == SERVER_MESSAGES["ko"]["invalid_locale"]
    )
    assert (
        translate_server_message("invalid_locale", None)
        == SERVER_MESSAGES["ko"]["invalid_locale"]
    )
    assert (
        translate_server_message("invalid_locale", "ja")
        == SERVER_MESSAGES["ja"]["invalid_locale"]
    )
    assert (
        translate_server_message("invalid_locale", "fr")
        == SERVER_MESSAGES["ko"]["invalid_locale"]
    )
    assert translate_server_message("unknown_key", "en") == "unknown_key"

    formatted = translate_server_message(
        "server_locale_conflict_detail", "en", current_locale="ja"
    )
    assert (
        formatted == "The server language changed to ja. Please check the latest value."
    )
    assert "{" not in formatted
    assert (
        translate_server_message("server_locale_conflict_detail", "ko")
        == SERVER_MESSAGES["ko"]["server_locale_conflict_detail"]
    )
    assert (
        translate_server_message("invalid_locale", "ko", extra="ignored")
        == SERVER_MESSAGES["ko"]["invalid_locale"]
    )
