"""Tests for the optional log file stream in the server logging setup."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from pda_api import server as server_module
from pda_api.server import _configure_logging


def _file_handlers() -> list[logging.FileHandler]:
    return [
        handler
        for handler in logging.getLogger().handlers
        if isinstance(handler, logging.FileHandler)
    ]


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
