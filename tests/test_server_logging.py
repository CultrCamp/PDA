"""Tests for the optional log file stream in the server logging setup."""

from __future__ import annotations

import logging
import logging.handlers
import os
import stat
from pathlib import Path

import pytest

from pda_api import server as server_module
from pda_api.server import _configure_logging
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import InstallConfig


def _file_handlers() -> list[logging.FileHandler]:
    return [
        handler
        for handler in logging.getLogger().handlers
        if isinstance(handler, logging.FileHandler)
    ]


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


POSIX_ONLY = pytest.mark.skipif(
    os.name != "posix",
    reason="POSIX mode bits; Windows uses inherited NTFS ACLs instead",
)


@pytest.fixture
def isolated_root_logger(monkeypatch: pytest.MonkeyPatch):
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    saved_handler = server_module._log_file_handler
    root.handlers.clear()
    monkeypatch.setattr(server_module, "_log_file_handler", None)
    try:
        yield root
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
            if handler not in saved_handlers:
                handler.close()
        for handler in saved_handlers:
            root.addHandler(handler)
        root.setLevel(saved_level)
        monkeypatch.setattr(server_module, "_log_file_handler", saved_handler)


def test_configure_logging_creates_no_file_stream_without_log_file(
    isolated_root_logger: logging.Logger,
) -> None:
    _configure_logging(debug=False)
    assert _file_handlers() == []
    assert server_module._log_file_handler is None


def test_configure_logging_attaches_file_stream_when_log_file_is_set(
    tmp_path: Path, isolated_root_logger: logging.Logger
) -> None:
    target = tmp_path / "logs" / "server.log"
    _configure_logging(debug=True, log_file=target)
    assert target.is_file()
    handlers = _file_handlers()
    assert len(handlers) == 1
    assert handlers[0].baseFilename == str(target.resolve())
    assert server_module._log_file_handler is handlers[0]

    logging.getLogger("pda_test").debug("file-stream-marker")
    handlers[0].flush()
    content = target.read_text(encoding="utf-8")
    assert "file-stream-marker" in content
    assert "DEBUG pda_test" in content


def test_configure_logging_is_idempotent_for_same_log_file(
    tmp_path: Path, isolated_root_logger: logging.Logger
) -> None:
    target = tmp_path / "server.log"
    _configure_logging(debug=False, log_file=target)
    _configure_logging(debug=True, log_file=target)
    handlers = _file_handlers()
    assert len(handlers) == 1
    assert handlers[0].level == logging.DEBUG


def test_configure_logging_replaces_previous_log_file_stream(
    tmp_path: Path, isolated_root_logger: logging.Logger
) -> None:
    first = tmp_path / "first.log"
    second = tmp_path / "second.log"
    _configure_logging(debug=False, log_file=first)
    _configure_logging(debug=False, log_file=second)
    handlers = _file_handlers()
    assert [handler.baseFilename for handler in handlers] == [str(second.resolve())]
    assert first.is_file() and second.is_file()


def test_configure_logging_keeps_running_without_file_stream_when_path_is_invalid(
    tmp_path: Path, isolated_root_logger: logging.Logger
) -> None:
    directory = tmp_path / "as-directory"
    directory.mkdir()
    _configure_logging(debug=False, log_file=directory)
    assert _file_handlers() == []
    assert server_module._log_file_handler is None


def test_configure_logging_quiets_aiosqlite_even_in_debug_mode(
    tmp_path: Path, isolated_root_logger: logging.Logger
) -> None:
    aiosqlite = logging.getLogger("aiosqlite")
    saved_level = aiosqlite.level
    aiosqlite.setLevel(logging.DEBUG)
    try:
        _configure_logging(debug=True, log_file=tmp_path / "server.log")
        assert aiosqlite.level == logging.WARNING
        _configure_logging(debug=False)
        assert aiosqlite.level == logging.WARNING
    finally:
        aiosqlite.setLevel(saved_level)


def test_configure_logging_drops_keepalive_and_ping_pong_debug_logs(
    tmp_path: Path, isolated_root_logger: logging.Logger
) -> None:
    target = tmp_path / "server.log"
    uvicorn_error = logging.getLogger("uvicorn.error")
    saved_level = uvicorn_error.level
    try:
        _configure_logging(debug=True, log_file=target)
        uvicorn_error.setLevel(logging.DEBUG)
        uvicorn_error.debug('> TEXT \'{"type":"keepalive"}\' [22 bytes]')
        uvicorn_error.debug("< PONG '' [4 bytes]")
        uvicorn_error.debug("> PING '' [0 bytes]")
        uvicorn_error.debug("% sent keepalive ping")
        uvicorn_error.debug('> TEXT \'{"type":"chat"}\' [20 bytes]')
        handler = server_module._log_file_handler
        assert handler is not None
        handler.flush()
        content = target.read_text(encoding="utf-8")
    finally:
        uvicorn_error.setLevel(saved_level)
    assert "keepalive" not in content
    assert "PING" not in content
    assert "PONG" not in content
    assert '"type":"chat"' in content


def test_keepalive_logs_are_trace_level_below_debug(
    isolated_root_logger: logging.Logger,
) -> None:
    uvicorn_error = logging.getLogger("uvicorn.error")
    saved_level = uvicorn_error.level
    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Capture()
    try:
        _configure_logging(debug=True)
        uvicorn_error.setLevel(server_module._TRACE_LOG_LEVEL)
        isolated_root_logger.addHandler(handler)
        uvicorn_error.debug('> TEXT \'{"type":"keepalive"}\' [22 bytes]')
        uvicorn_error.debug("> PING '' [0 bytes]")
    finally:
        isolated_root_logger.removeHandler(handler)
        uvicorn_error.setLevel(saved_level)
    assert [record.levelname for record in records] == ["TRACE", "TRACE"]
    assert [record.levelno for record in records] == [
        server_module._TRACE_LOG_LEVEL,
        server_module._TRACE_LOG_LEVEL,
    ]


def test_configure_logging_uses_size_rotating_handler_with_defaults(
    tmp_path: Path, isolated_root_logger: logging.Logger
) -> None:
    target = tmp_path / "logs" / "server.log"
    _configure_logging(debug=False, log_file=target)
    handlers = _file_handlers()
    assert len(handlers) == 1
    assert isinstance(handlers[0], logging.handlers.RotatingFileHandler)
    assert handlers[0].maxBytes == 10 * 1024 * 1024
    assert handlers[0].backupCount == 5


def test_configure_logging_updates_rotation_limits_for_same_log_file(
    tmp_path: Path, isolated_root_logger: logging.Logger
) -> None:
    target = tmp_path / "server.log"
    _configure_logging(
        debug=False,
        log_file=target,
        log_max_bytes=2048,
        log_backup_count=1,
    )
    _configure_logging(
        debug=False,
        log_file=target,
        log_max_bytes=4096,
        log_backup_count=3,
    )
    handlers = _file_handlers()
    assert len(handlers) == 1
    assert handlers[0].maxBytes == 4096
    assert handlers[0].backupCount == 3


@POSIX_ONLY
def test_configure_logging_creates_owner_only_log_file_and_directory_on_posix(
    tmp_path: Path, isolated_root_logger: logging.Logger
) -> None:
    target = tmp_path / "logs" / "server.log"
    _configure_logging(debug=False, log_file=target)
    assert target.is_file()
    assert _mode(target) == 0o600
    assert _mode(target.parent) == 0o700


@POSIX_ONLY
def test_configure_logging_tightens_existing_log_file_without_chmodding_parent_on_posix(
    tmp_path: Path, isolated_root_logger: logging.Logger
) -> None:
    directory = tmp_path / "logs"
    directory.mkdir()
    directory.chmod(0o755)
    target = directory / "server.log"
    target.write_text("existing-line\n", encoding="utf-8")
    target.chmod(0o644)

    _configure_logging(debug=False, log_file=target)

    assert _mode(target) == 0o600
    assert _mode(directory) == 0o755
    logging.getLogger("pda_test").warning("append-marker")
    handler = server_module._log_file_handler
    assert handler is not None
    handler.flush()
    content = target.read_text(encoding="utf-8")
    assert content.startswith("existing-line\n")
    assert "append-marker" in content


@POSIX_ONLY
@pytest.mark.parametrize("directory_mode", [0o755, 0o1755, 0o777, 0o1777])
def test_configure_logging_preserves_existing_parent_directory_permissions_on_posix(
    tmp_path: Path,
    isolated_root_logger: logging.Logger,
    directory_mode: int,
) -> None:
    directory = tmp_path / "shared-logs"
    directory.mkdir()
    directory.chmod(directory_mode)
    target = directory / "server.log"

    _configure_logging(debug=False, log_file=target)

    assert _mode(directory) == directory_mode
    assert target.is_file()
    assert _mode(target) == 0o600


def test_debug_reload_parent_skips_file_handler_and_factory_child_owns_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_root_logger: logging.Logger,
) -> None:
    target = tmp_path / "logs" / "server.log"
    install = InstallConfig(
        schema_version=1,
        server=ServerEnvConfig.model_validate(
            {
                "postgres_host": "db.example.test",
                "postgres_database": "pda",
                "postgres_username": "owner",
                "origin": "https://localhost:9444",
                "debug": True,
                "log_file": str(target),
            }
        ),
        providers=(),
    )
    monkeypatch.setattr(
        server_module,
        "resolve_config_path",
        lambda explicit=None: tmp_path / "config.yaml",
    )
    monkeypatch.setattr(
        server_module, "load_boot_install_config", lambda _path: install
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
    assert _file_handlers() == []
    assert server_module._log_file_handler is None
    assert not target.exists()

    monkeypatch.setattr(
        server_module, "create_server_app", lambda *args, **kwargs: object()
    )
    server_module.create_server_app_from_config()
    handlers = _file_handlers()
    assert len(handlers) == 1
    assert handlers[0].baseFilename == str(target.resolve())
    assert target.is_file()


def test_configure_logging_rotates_bounded_log_files_with_owner_only_permissions(
    tmp_path: Path, isolated_root_logger: logging.Logger
) -> None:
    target = tmp_path / "logs" / "server.log"
    _configure_logging(
        debug=False,
        log_file=target,
        log_max_bytes=1024,
        log_backup_count=2,
    )
    if os.name == "posix":
        existing_backup = target.with_name("server.log.1")
        existing_backup.write_text("old-backup\n", encoding="utf-8")
        existing_backup.chmod(0o644)

    logger = logging.getLogger("pda_rotation_test")
    for index in range(60):
        logger.info("rotation-marker-%03d %s", index, "x" * 100)
    handler = server_module._log_file_handler
    assert handler is not None
    handler.flush()

    assert target.stat().st_size <= 1024
    first = target.with_name("server.log.1")
    second = target.with_name("server.log.2")
    assert first.is_file()
    assert second.is_file()
    assert not target.with_name("server.log.3").exists()
    if os.name == "posix":
        assert _mode(target) == 0o600
        assert _mode(first) == 0o600
        assert _mode(second) == 0o600
