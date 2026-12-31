"""Tests for the server's unified ``pda_logging`` configuration path (LOG-42)."""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import FastAPI

from pda_api import server as server_module
from pda_api.setup_token import announce_setup_token
from pda_logging import (
    TRACE_LEVEL_NUM,
    LoggingRuntimeConfig,
    LogLevel,
    SafeFormatter,
    shutdown_logging,
)
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import InstallConfig, write_install_config

POSIX_ONLY = pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX mode bits; Windows uses inherited NTFS ACLs instead",
)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)


def _server_config(**overrides: Any) -> ServerEnvConfig:
    data: dict[str, Any] = {
        "postgres_host": "db.example.test",
        "postgres_database": "pda",
        "postgres_username": "owner",
        "origin": "https://localhost:9444",
        "timezone": "Asia/Seoul",
    }
    data.update(overrides)
    return ServerEnvConfig.model_validate(data)


def _install_config(
    logging_config: dict[str, Any] | None = None, *, debug: bool = False
) -> InstallConfig:
    server_data: dict[str, Any] = {
        "postgres_host": "db.example.test",
        "postgres_database": "pda",
        "postgres_username": "owner",
        "origin": "https://localhost:9444",
        "timezone": "Asia/Seoul",
        "debug": debug,
    }
    if logging_config is not None:
        server_data["logging"] = logging_config
    return InstallConfig(
        schema_version=1,
        server=ServerEnvConfig.model_validate(server_data),
        providers=(),
    )


def test_bootstrap_logging_runtime_config_forcibly_enables_all_logging() -> None:
    config = server_module._bootstrap_logging_runtime_config()

    assert isinstance(config, LoggingRuntimeConfig)
    assert config.level == LogLevel.TRACE
    assert config.debug is True
    assert config.sampling == "off"
    assert config.file is None
    assert config.format == "console"
    assert config.third_party_levels == {
        "aiosqlite": LogLevel.TRACE,
        "httpx": LogLevel.TRACE,
        "uvicorn": LogLevel.TRACE,
    }


def test_bootstrap_logging_keeps_redaction_and_setup_token_stdout_only(
    capsys: pytest.CaptureFixture[str],
) -> None:
    server_module._configure_bootstrap_logging()

    logging.getLogger("pda_test").warning("api_key=SYNTH_BOOTSTRAP_SECRET")
    announce_setup_token("SYNTH_BOOTSTRAP_TOKEN")
    assert shutdown_logging(timeout=2.0) is True

    captured = capsys.readouterr()
    assert "SYNTH_BOOTSTRAP_SECRET" not in captured.err
    assert "<redacted>" in captured.err
    assert "setup_token=SYNTH_BOOTSTRAP_TOKEN" in captured.out
    assert "SYNTH_BOOTSTRAP_TOKEN" not in captured.err


def test_create_server_app_from_config_switches_bootstrap_logging_to_config_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.yaml"
    target = tmp_path / "logs" / "server.log"
    bootstrap_app = FastAPI()
    monkeypatch.setattr(
        server_module, "resolve_config_path", lambda explicit=None: config_path
    )
    monkeypatch.setattr(
        server_module, "create_bootstrap_setup_app", lambda **kwargs: bootstrap_app
    )

    assert server_module.create_server_app_from_config() is bootstrap_app

    root = logging.getLogger()
    assert root.level == TRACE_LEVEL_NUM
    assert len(root.handlers) == 1
    for name in ("aiosqlite", "httpx", "uvicorn"):
        assert logging.getLogger(name).level == TRACE_LEVEL_NUM, name

    config_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": {
                    "postgres_host": "db.example.test",
                    "postgres_database": "pda",
                    "postgres_username": "owner",
                    "origin": "https://localhost:9444",
                    "logging": {"level": "warning", "file": str(target)},
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        server_module, "create_server_app", lambda *args, **kwargs: object()
    )

    assert server_module.create_server_app_from_config() is not None

    assert root.level == logging.WARNING
    assert logging.getLogger("aiosqlite").level == logging.WARNING
    assert logging.getLogger("httpx").level == logging.NOTSET
    assert logging.getLogger("uvicorn").level == logging.NOTSET
    assert len(root.handlers) == 1
    assert isinstance(root.handlers[0].formatter, SafeFormatter)

    logging.getLogger("pda_test").warning("configured-marker")
    logging.getLogger("pda_test").debug("trace-marker")
    assert shutdown_logging(timeout=2.0) is True
    content = target.read_text(encoding="utf-8")
    assert content.count("configured-marker") == 1
    assert "trace-marker" not in content


def test_main_replaces_bootstrap_logging_with_config_yaml_logging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.yaml"
    target = tmp_path / "logs" / "server.log"
    install = _install_config({"level": "warning", "file": str(target)})
    monkeypatch.setattr(
        server_module, "resolve_config_path", lambda explicit=None: config_path
    )
    monkeypatch.setattr(
        server_module,
        "_ensure_localhost_cert",
        lambda _directory: (tmp_path / "key.pem", tmp_path / "cert.pem"),
    )
    bootstrap_levels: list[int] = []

    def fake_bootstrap_app(
        *, config_path: Path, on_saved: Callable[[], None] | None = None
    ) -> FastAPI:
        bootstrap_levels.append(logging.getLogger().level)
        write_install_config(config_path, install)
        if on_saved is not None:
            on_saved()
        return FastAPI()

    monkeypatch.setattr(
        server_module, "create_bootstrap_setup_app", fake_bootstrap_app
    )

    class FakeServer:
        def __init__(self, config: Any) -> None:
            self.config = config

        def run(self) -> None:
            pass

    monkeypatch.setattr(server_module.uvicorn, "Server", FakeServer)
    monkeypatch.setattr(
        server_module, "create_server_app", lambda *args, **kwargs: object()
    )
    run_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        server_module.uvicorn,
        "run",
        lambda *args, **kwargs: run_calls.append(kwargs),
    )

    server_module.main(["--config", str(config_path)])

    assert bootstrap_levels == [TRACE_LEVEL_NUM]
    assert len(run_calls) == 1
    root = logging.getLogger()
    assert root.level == logging.WARNING
    assert logging.getLogger("aiosqlite").level == logging.WARNING
    assert logging.getLogger("httpx").level == logging.NOTSET
    assert len(root.handlers) == 1

    logging.getLogger("pda_test").warning("main-configured-marker")
    assert shutdown_logging(timeout=2.0) is True
    assert "main-configured-marker" in target.read_text(encoding="utf-8")


def test_legacy_logging_shims_are_removed() -> None:
    for name in (
        "_configure_logging",
        "_SecureRotatingFileHandler",
        "_log_file_handler",
        "_TRACE_LOG_LEVEL",
        "_LOG_FORMAT",
        "_QUIET_LOGGERS",
        "_restrict_log_permissions",
        "_prepare_log_path",
        "_resolved_logging_config",
        "_resolved_log_file",
        "load_boot_install_config",
    ):
        assert not hasattr(server_module, name), name


def test_logging_runtime_config_maps_nested_server_logging() -> None:
    config = _server_config(
        debug=True,
        logging={
            "level": "warning",
            "component_levels": {"pda_worker": "debug"},
            "third_party_levels": {"aiosqlite": "error"},
            "format": "json",
            "timezone": "UTC",
            "file": "deploy/logs/server.log",
            "max_bytes": 4096,
            "backup_count": 3,
            "max_field_length": 128,
            "max_line_bytes": 1024,
            "sampling": 0.5,
        },
    )

    runtime_config = server_module._logging_runtime_config(config)

    assert isinstance(runtime_config, LoggingRuntimeConfig)
    assert runtime_config.level == LogLevel.WARNING
    assert runtime_config.debug is True
    assert runtime_config.component_levels == {"pda_worker": LogLevel.DEBUG}
    assert runtime_config.third_party_levels == {"aiosqlite": LogLevel.ERROR}
    assert runtime_config.format == "json"
    assert runtime_config.timezone == "UTC"
    assert runtime_config.file == "deploy/logs/server.log"
    assert runtime_config.max_bytes == 4096
    assert runtime_config.backup_count == 3
    assert runtime_config.max_field_length == 128
    assert runtime_config.max_line_bytes == 1024
    assert runtime_config.sampling == 0.5


def test_logging_runtime_config_uses_server_timezone_when_logging_timezone_is_null() -> (
    None
):
    config = _server_config(
        timezone="Europe/Berlin",
        logging={"timezone": None},
    )

    runtime_config = server_module._logging_runtime_config(config)

    assert runtime_config.timezone == "Europe/Berlin"


def test_logging_runtime_config_derives_debug_from_server_debug_without_logging() -> (
    None
):
    config = _server_config(debug=True)

    runtime_config = server_module._logging_runtime_config(config)

    assert runtime_config.level == LogLevel.DEBUG


def test_logging_runtime_config_explicit_level_wins_over_server_debug() -> None:
    config = _server_config(debug=True, logging={"level": "info"})

    runtime_config = server_module._logging_runtime_config(config)

    assert runtime_config.level == LogLevel.INFO


def test_configure_server_logging_installs_single_root_handler(
    tmp_path: Path,
) -> None:
    target = tmp_path / "logs" / "server.log"
    config = _server_config(
        logging={"level": "debug", "file": str(target)},
    )

    server_module._configure_server_logging(config)

    root = logging.getLogger()
    assert len(root.handlers) == 1
    assert isinstance(root.handlers[0].formatter, SafeFormatter)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        assert logger.handlers == []
        assert logger.propagate is True

    logging.getLogger("pda_test").debug("server-file-marker")
    assert shutdown_logging(timeout=2.0) is True
    assert target.is_file()
    assert "server-file-marker" in target.read_text(encoding="utf-8")


def test_configure_server_logging_reconfiguration_does_not_duplicate_output(
    tmp_path: Path,
) -> None:
    target = tmp_path / "server.log"
    config = _server_config(logging={"level": "info", "file": str(target)})

    server_module._configure_server_logging(config)
    server_module._configure_server_logging(config)

    assert len(logging.getLogger().handlers) == 1
    logging.getLogger("pda_test").info("single-marker")
    assert shutdown_logging(timeout=2.0) is True
    content = target.read_text(encoding="utf-8")
    assert content.count("single-marker") == 1


def test_configure_server_logging_keeps_console_when_file_path_is_invalid(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    directory = tmp_path / "as-directory"
    directory.mkdir()
    config = _server_config(logging={"level": "info", "file": str(directory)})

    server_module._configure_server_logging(config)

    logging.getLogger("pda_test").info("console-marker")
    assert shutdown_logging(timeout=2.0) is True
    assert "console-marker" in capsys.readouterr().err


def test_configure_server_logging_applies_noise_suppression_and_keepalive_demotion(
    tmp_path: Path,
) -> None:
    target = tmp_path / "server.log"
    config = _server_config(logging={"level": "debug", "file": str(target)})
    server_module._configure_server_logging(config)

    aiosqlite = logging.getLogger("aiosqlite")
    assert aiosqlite.level == logging.WARNING
    uvicorn_error = logging.getLogger("uvicorn.error")
    saved_level = uvicorn_error.level
    try:
        uvicorn_error.setLevel(logging.DEBUG)
        uvicorn_error.debug('> TEXT \'{"type":"keepalive"}\' [22 bytes]')
        uvicorn_error.debug("< PONG '' [4 bytes]")
        uvicorn_error.debug("> PING '' [0 bytes]")
        uvicorn_error.debug('> TEXT \'{"type":"chat"}\' [20 bytes]')
        assert shutdown_logging(timeout=2.0) is True
        content = target.read_text(encoding="utf-8")
    finally:
        uvicorn_error.setLevel(saved_level)

    assert "keepalive" not in content
    assert "PING" not in content
    assert "PONG" not in content
    assert "chat" in content


def test_configure_server_logging_keeps_keepalive_observable_at_trace(
    tmp_path: Path,
) -> None:
    target = tmp_path / "server.log"
    config = _server_config(logging={"level": "trace", "file": str(target)})
    server_module._configure_server_logging(config)

    uvicorn_error = logging.getLogger("uvicorn.error")
    uvicorn_error.debug('> TEXT \'{"type":"keepalive"}\' [22 bytes]')
    uvicorn_error.debug("> PING '' [0 bytes]")
    assert shutdown_logging(timeout=2.0) is True
    content = target.read_text(encoding="utf-8")

    assert content.count("TRACE") == 2
    assert "keepalive" in content
    assert "> PING" in content


@POSIX_ONLY
def test_configure_server_logging_creates_owner_only_file_and_directory(
    tmp_path: Path,
) -> None:
    target = tmp_path / "logs" / "server.log"
    config = _server_config(logging={"level": "info", "file": str(target)})

    server_module._configure_server_logging(config)
    assert shutdown_logging(timeout=2.0) is True

    assert target.is_file()
    assert _mode(target) == 0o600
    assert _mode(target.parent) == 0o700


@POSIX_ONLY
def test_configure_server_logging_preserves_existing_parent_directory_permissions(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "shared-logs"
    directory.mkdir()
    directory.chmod(0o755)
    target = directory / "server.log"
    config = _server_config(logging={"level": "info", "file": str(target)})

    server_module._configure_server_logging(config)
    assert shutdown_logging(timeout=2.0) is True

    assert _mode(directory) == 0o755
    assert target.is_file()
    assert _mode(target) == 0o600


def test_debug_reload_parent_skips_file_writer_and_factory_child_owns_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = tmp_path / "logs" / "server.log"
    install = _install_config(
        {"level": "debug", "file": str(target), "max_bytes": 4096, "backup_count": 2},
        debug=True,
    )
    monkeypatch.setattr(
        server_module,
        "resolve_config_path",
        lambda explicit=None: tmp_path / "config.yaml",
    )
    monkeypatch.setattr(
        server_module, "load_install_config_for_boot", lambda _path: install
    )
    monkeypatch.setattr(
        server_module,
        "_ensure_localhost_cert",
        lambda _directory: (tmp_path / "key.pem", tmp_path / "cert.pem"),
    )
    run_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        server_module.uvicorn,
        "run",
        lambda *args, **kwargs: run_calls.append(kwargs),
    )
    previous = os.environ.get("PDA_CONFIG_FILE")
    try:
        server_module.main(["--config", str(tmp_path / "config.yaml")])
    finally:
        if previous is None:
            os.environ.pop("PDA_CONFIG_FILE", None)
        else:
            os.environ["PDA_CONFIG_FILE"] = previous

    assert len(run_calls) == 1
    assert run_calls[0]["reload"] is True
    assert not target.exists()

    monkeypatch.setattr(
        server_module, "create_server_app", lambda *args, **kwargs: object()
    )
    server_module.create_server_app_from_config()
    assert target.is_file()


def test_create_server_app_from_config_migrates_legacy_logging_and_configures_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.yaml"
    target = tmp_path / "logs" / "server.log"
    config_path.write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "server": {
                    "postgres_host": "db.example.test",
                    "postgres_database": "pda",
                    "postgres_username": "owner",
                    "origin": "https://localhost:9444",
                    "debug": True,
                    "log_file": str(target),
                    "log_max_bytes": 2048,
                    "log_backup_count": 1,
                    "chat_logging": True,
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        server_module, "resolve_config_path", lambda explicit=None: config_path
    )
    captured: dict[str, ServerEnvConfig] = {}

    def fake_create(
        config: ServerEnvConfig,
        *,
        config_path: Path | None = None,
        boot_providers: tuple[object, ...] | None = None,
    ) -> object:
        del config_path, boot_providers
        captured["config"] = config
        return object()

    monkeypatch.setattr(server_module, "create_server_app", fake_create)

    assert server_module.create_server_app_from_config() is not None

    config = captured["config"]
    logging_config = config.logging
    assert logging_config is not None
    assert logging_config.level == "debug"
    assert logging_config.file == str(target)
    assert logging_config.max_bytes == 2048
    assert logging_config.backup_count == 1
    assert logging_config.chat_logging is True
    assert config.resolved_logging.chat_logging is True
    assert target.is_file()

    raw = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    for legacy_key in ("chat_logging", "log_file", "log_max_bytes", "log_backup_count"):
        assert legacy_key not in raw["server"]
    assert raw["server"]["logging"]["file"] == str(target)
    assert raw["server"]["logging"]["level"] == "debug"
