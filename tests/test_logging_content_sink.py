"""Tests for the isolated content file sink (LOG-09)."""

from __future__ import annotations

import json
import logging
import os
import stat
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

import pda_logging.content_sink as content_sink_module
from pda_logging.content import (
    CONTENT_SINK_UNAVAILABLE_REASON,
    ContentSinkProtocol,
)
from pda_logging.content_sink import (
    CONTENT_SINK_UNAVAILABLE_EVENT,
    DEFAULT_BACKUP_COUNT,
    DEFAULT_MAX_BYTES,
    ContentFileSink,
    open_content_file_sink,
)


class OperationalRecorder:
    """Records operational emit calls made by sink startup handling."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls: list[dict[str, Any]] = []

    def __call__(self, component: str, event: str, **kwargs: Any) -> None:
        with self._lock:
            self.calls.append(
                {"component": component, "event": event, **kwargs}
            )


class _PosixOsProxy:
    """Proxy ``os`` with POSIX name and recorded chmod calls."""

    def __init__(self, chmod_calls: list[tuple[Path, int]]) -> None:
        self.name = "posix"
        self._chmod_calls = chmod_calls

    def chmod(self, path: Any, mode: int) -> None:
        self._chmod_calls.append((Path(path), mode))
        os.chmod(path, mode)

    def __getattr__(self, name: str) -> Any:
        return getattr(os, name)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    return [
        json.loads(line)
        for line in text.splitlines()
        if line.strip()
    ]


def _wait_until(predicate: Callable[[], bool], timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    assert predicate()


def test_content_sink_defaults() -> None:
    assert DEFAULT_MAX_BYTES == 10_485_760
    assert DEFAULT_BACKUP_COUNT == 5


def test_writes_isolated_jsonl_separate_from_operational_log(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    operational_path = tmp_path / "server.log"
    operational_path.write_text("operational line\n", encoding="utf-8")
    content_path = tmp_path / "content.log"

    sink = open_content_file_sink(content_path)
    assert sink.enabled is True
    sink_protocol: ContentSinkProtocol = sink
    raw_marker = "SYNTHETIC_RAW_CONTENT_ISOLATED_TO_CONTENT_FILE"

    with caplog.at_level(logging.DEBUG):
        sink_protocol.write_content(
            {
                "content": True,
                "category": "chat_logging",
                "user_message": raw_marker,
            }
        )
        assert sink.flush(timeout=2.0) is True
        assert sink.close(timeout=2.0) is True

    assert operational_path.read_text(encoding="utf-8") == "operational line\n"
    records = _read_jsonl(content_path)
    assert len(records) == 1
    assert records[0]["content"] is True
    assert records[0]["category"] == "chat_logging"
    assert records[0]["user_message"] == raw_marker
    assert raw_marker not in operational_path.read_text(encoding="utf-8")
    assert raw_marker not in caplog.text


def test_posix_permissions_on_active_file_and_new_parent_directories(
    tmp_path: Path,
) -> None:
    if os.name != "posix":
        pytest.skip("POSIX permission bits are only enforced on POSIX hosts")
    content_path = tmp_path / "nested" / "private" / "content.log"

    sink = open_content_file_sink(content_path, max_bytes=80, backup_count=2)
    try:
        assert stat.S_IMODE(content_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(content_path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(content_path.parent.parent.stat().st_mode) == 0o700

        sink.write_content({"content": True, "text": "x" * 80})
        sink.write_content({"content": True, "text": "y" * 80})
        assert sink.close(timeout=2.0) is True
    finally:
        sink.close(timeout=1.0)

    backup = Path(f"{content_path}.1")
    assert backup.exists()
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600


def test_permission_proxy_requests_0600_files_and_0700_parent_directories(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chmod_calls: list[tuple[Path, int]] = []
    monkeypatch.setattr(content_sink_module, "os", _PosixOsProxy(chmod_calls))
    content_path = tmp_path / "nested" / "private" / "content.log"

    sink = open_content_file_sink(content_path, max_bytes=80, backup_count=2)
    try:
        sink.write_content({"content": True, "text": "x" * 80})
        sink.write_content({"content": True, "text": "y" * 80})
        assert sink.close(timeout=2.0) is True
    finally:
        sink.close(timeout=1.0)

    assert (content_path, 0o600) in chmod_calls
    assert (content_path.parent, 0o700) in chmod_calls
    assert (content_path.parent.parent, 0o700) in chmod_calls
    assert (Path(f"{content_path}.1"), 0o600) in chmod_calls


def test_size_based_rotation_respects_max_bytes_and_backup_count(
    tmp_path: Path,
) -> None:
    content_path = tmp_path / "content.log"
    sink = open_content_file_sink(
        content_path,
        max_bytes=200,
        backup_count=2,
    )
    try:
        for index in range(5):
            sink.write_content(
                {
                    "content": True,
                    "category": "chat_logging",
                    "n": index,
                    "text": "x" * 100,
                }
            )
        assert sink.close(timeout=2.0) is True
    finally:
        sink.close(timeout=1.0)

    active_records = _read_jsonl(content_path)
    first_backup = _read_jsonl(Path(f"{content_path}.1"))
    second_backup = _read_jsonl(Path(f"{content_path}.2"))

    assert [record["n"] for record in active_records] == [4]
    assert [record["n"] for record in first_backup] == [3]
    assert [record["n"] for record in second_backup] == [2]
    assert not Path(f"{content_path}.3").exists()
    for record in active_records + first_backup + second_backup:
        assert record["content"] is True


def test_retention_days_prunes_old_rotated_content_backups_only(
    tmp_path: Path,
) -> None:
    fake_now = 1_800_000_000.0
    content_path = tmp_path / "content.log"
    old_backup = Path(f"{content_path}.1")
    fresh_backup = Path(f"{content_path}.2")
    old_backup.write_text("old\n", encoding="utf-8")
    fresh_backup.write_text("fresh\n", encoding="utf-8")
    old_mtime = fake_now - 2 * 86_400
    fresh_mtime = fake_now - 3_600
    os.utime(old_backup, (old_mtime, old_mtime))
    os.utime(fresh_backup, (fresh_mtime, fresh_mtime))

    operational_path = tmp_path / "server.log"
    operational_backup = tmp_path / "server.log.1"
    operational_path.write_text("operational\n", encoding="utf-8")
    operational_backup.write_text("operational old\n", encoding="utf-8")
    os.utime(operational_path, (old_mtime, old_mtime))
    os.utime(operational_backup, (old_mtime, old_mtime))

    sink = open_content_file_sink(
        content_path,
        retention_days=1,
        now_fn=lambda: fake_now,
    )
    try:
        assert sink.enabled is True
    finally:
        assert sink.close(timeout=2.0) is True

    assert not old_backup.exists()
    assert fresh_backup.exists()
    assert operational_path.exists()
    assert operational_backup.exists()


def test_retention_days_prunes_old_backups_during_rotation(
    tmp_path: Path,
) -> None:
    fake_now = 1_800_000_000.0
    content_path = tmp_path / "content.log"
    operational_path = tmp_path / "server.log"
    operational_path.write_text("operational\n", encoding="utf-8")

    sink = open_content_file_sink(
        content_path,
        max_bytes=100,
        backup_count=3,
        retention_days=1,
        now_fn=lambda: fake_now,
    )
    try:
        fresh_existing = Path(f"{content_path}.2")
        fresh_existing.write_text("recent\n", encoding="utf-8")
        fresh_mtime = fake_now - 3_600
        os.utime(fresh_existing, (fresh_mtime, fresh_mtime))

        old_existing = Path(f"{content_path}.1")
        old_existing.write_text("stale\n", encoding="utf-8")
        old_mtime = fake_now - 2 * 86_400
        os.utime(old_existing, (old_mtime, old_mtime))

        sink.write_content({"content": True, "text": "a" * 100})
        sink.write_content({"content": True, "text": "b" * 100})
        assert sink.flush(timeout=2.0) is True
    finally:
        assert sink.close(timeout=2.0) is True

    assert Path(f"{content_path}.1").exists()
    assert not Path(f"{content_path}.2").exists()
    assert Path(f"{content_path}.3").exists()
    assert operational_path.exists()


def test_retention_days_none_keeps_old_backups(tmp_path: Path) -> None:
    fake_now = 1_800_000_000.0
    content_path = tmp_path / "content.log"
    old_backup = Path(f"{content_path}.1")
    old_backup.write_text("stale\n", encoding="utf-8")
    old_mtime = fake_now - 30 * 86_400
    os.utime(old_backup, (old_mtime, old_mtime))

    sink = open_content_file_sink(
        content_path,
        max_bytes=100,
        backup_count=3,
        retention_days=None,
        now_fn=lambda: fake_now,
    )
    try:
        assert sink.prune_expired_backups() == 0
        sink.write_content({"content": True, "text": "a" * 100})
        sink.write_content({"content": True, "text": "b" * 100})
        assert sink.close(timeout=2.0) is True
    finally:
        sink.close(timeout=1.0)

    assert Path(f"{content_path}.1").exists()
    assert Path(f"{content_path}.2").exists()


def test_queue_saturation_drops_without_blocking(tmp_path: Path) -> None:
    content_path = tmp_path / "content.log"
    sink = open_content_file_sink(content_path, queue_maxsize=2)
    started = threading.Event()
    release = threading.Event()
    original_write_line = sink._write_line

    def blocking_write_line(line: str) -> None:
        started.set()
        release.wait(5.0)
        original_write_line(line)

    sink._write_line = blocking_write_line  # type: ignore[method-assign]
    try:
        sink.write_content({"content": True, "n": 0})
        assert started.wait(2.0)

        sink.write_content({"content": True, "n": 1})
        sink.write_content({"content": True, "n": 2})

        before = time.monotonic()
        sink.write_content({"content": True, "n": 3})
        elapsed = time.monotonic() - before

        assert elapsed < 0.5
        assert sink.dropped_count == 1
        assert sink.failure_count == 0

        release.set()
        assert sink.close(timeout=2.0) is True
    finally:
        release.set()
        sink.close(timeout=1.0)

    records = _read_jsonl(content_path)
    assert [record["n"] for record in records] == [0, 1, 2]


def test_write_failure_counts_and_never_leaks_raw_content_to_operational_logs(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    content_path = tmp_path / "content.log"
    sink = open_content_file_sink(content_path)
    raw_marker = "SYNTHETIC_RAW_CONTENT_ON_WRITE_FAILURE"

    def failing_write_line(line: str) -> None:
        raise RuntimeError(f"synthetic write failure for {raw_marker}")

    sink._write_line = failing_write_line  # type: ignore[method-assign]
    try:
        with caplog.at_level(logging.DEBUG):
            sink.write_content(
                {
                    "content": True,
                    "category": "chat_logging",
                    "user_message": raw_marker,
                }
            )
            assert sink.flush(timeout=2.0) is True
    finally:
        assert sink.close(timeout=2.0) is True

    assert sink.failure_count == 1
    assert sink.dropped_count == 1
    assert raw_marker not in caplog.text
    assert caplog.records == []


def test_open_failure_disables_sink_and_emits_safe_warning(
    tmp_path: Path,
) -> None:
    blocked_parent = tmp_path / "blocked"
    blocked_parent.write_text("not a directory\n", encoding="utf-8")
    content_path = blocked_parent / "content.log"
    operational = OperationalRecorder()

    sink = open_content_file_sink(
        content_path,
        operational_emit=operational,
    )

    assert sink.enabled is False
    assert sink.closed is True
    sink.write_content({"content": True, "user_message": "ignored"})
    assert sink.flush(timeout=1.0) is True
    assert sink.close(timeout=1.0) is True

    assert len(operational.calls) == 1
    call = operational.calls[0]
    assert call["component"] == "logging"
    assert call["event"] == CONTENT_SINK_UNAVAILABLE_EVENT
    assert call["event"] == "logging_content_sink_unavailable"
    assert call["reason"] == CONTENT_SINK_UNAVAILABLE_REASON
    assert call["fields"] == {
        "reason": CONTENT_SINK_UNAVAILABLE_REASON,
        "filename": "content.log",
    }
    rendered = repr(call)
    assert str(tmp_path) not in rendered
    assert str(content_path) not in rendered
    assert "not a directory" not in rendered
    assert "RuntimeError" not in rendered
    assert "OSError" not in rendered


def test_open_failure_default_warning_has_no_absolute_path_or_exception(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    target = tmp_path / "blocked_target"
    target.mkdir()

    with caplog.at_level(logging.WARNING):
        sink = open_content_file_sink(target)

    assert sink.enabled is False
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert CONTENT_SINK_UNAVAILABLE_EVENT in message
    assert CONTENT_SINK_UNAVAILABLE_REASON in message
    assert "blocked_target" in message
    assert str(tmp_path) not in message
    assert "PermissionError" not in message
    assert "IsADirectoryError" not in message
    assert "Errno" not in message


def test_bounded_close_flushes_cleanly(tmp_path: Path) -> None:
    content_path = tmp_path / "content.log"
    sink = open_content_file_sink(content_path, queue_maxsize=8)
    for index in range(5):
        sink.write_content({"content": True, "n": index})

    assert sink.close(timeout=2.0) is True

    records = _read_jsonl(content_path)
    assert [record["n"] for record in records] == [0, 1, 2, 3, 4]


def test_bounded_close_returns_false_promptly_on_hung_writer(
    tmp_path: Path,
) -> None:
    content_path = tmp_path / "content.log"
    sink = open_content_file_sink(content_path)
    started = threading.Event()
    release = threading.Event()
    original_write_line = sink._write_line

    def hung_write_line(line: str) -> None:
        started.set()
        release.wait(5.0)
        original_write_line(line)

    sink._write_line = hung_write_line  # type: ignore[method-assign]
    try:
        sink.write_content({"content": True, "n": 0})
        assert started.wait(2.0)

        before = time.monotonic()
        result = sink.close(timeout=0.1)
        elapsed = time.monotonic() - before

        assert result is False
        assert elapsed < 1.0
    finally:
        release.set()
        thread = sink._thread
        if thread is not None:
            thread.join(2.0)
        sink.close(timeout=1.0)

    assert thread is not None
    assert not thread.is_alive()
    records = _read_jsonl(content_path)
    assert [record["n"] for record in records] == [0]


def test_disabled_sink_ignores_records(tmp_path: Path) -> None:
    sink = ContentFileSink.disabled(tmp_path / "content.log")

    assert sink.enabled is False
    sink.write_content({"content": True, "text": "ignored"})
    assert sink.dropped_count == 0
    assert sink.failure_count == 0
    assert sink.flush(timeout=1.0) is True
    assert sink.close(timeout=1.0) is True
    assert not (tmp_path / "content.log").exists()


def test_write_content_accepts_protocol_mapping(tmp_path: Path) -> None:
    content_path = tmp_path / "content.log"
    sink = open_content_file_sink(content_path)
    record: Mapping[str, Any] = {"content": True, "text": "mapping"}
    try:
        sink.write_content(record)
        assert sink.flush(timeout=2.0) is True
    finally:
        assert sink.close(timeout=2.0) is True

    assert _read_jsonl(content_path) == [{"content": True, "text": "mapping"}]
