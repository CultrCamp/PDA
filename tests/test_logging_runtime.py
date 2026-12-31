"""Tests for the logging runtime (LOG-07)."""

from __future__ import annotations

import io
import json
import logging
import os
import stat
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from pathlib import Path
from typing import Any

import pytest

from pda_logging import (
    BoundedAsyncSink,
    ComponentLogger,
    LoggingRuntimeConfig,
    SafeFormatter,
    SafeSink,
    TraceCarrier,
    configure_logging,
    emit,
    emit_once,
    get_logger,
    shutdown_logging,
)
from pda_logging.context import clear_trace, start_trace, trace_scope
from pda_logging.schema import LogLevel
from pda_logging.testing import MemoryCaptureSink, make_envelope


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    clear_trace()
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)
    clear_trace()


class _FailingSink:
    def __init__(self) -> None:
        self.calls = 0

    def write(self, envelope: Any) -> None:
        self.calls += 1
        raise RuntimeError("synthetic sink failure")


class _BlockingSink:
    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.items: list[Any] = []

    def write(self, item: Any) -> None:
        self.started.set()
        self.release.wait(5.0)
        self.items.append(item)


def test_configure_logging_single_root_handler_no_duplicate_output() -> None:
    stream = io.StringIO()
    runtime = configure_logging(
        LoggingRuntimeConfig(level="info", stream=stream)
    )
    root = logging.getLogger()

    assert len(root.handlers) == 1
    assert root.handlers[0] is runtime.handler
    assert isinstance(root.handlers[0].formatter, SafeFormatter)
    assert logging.getLogger("chat").handlers == []

    assert emit("chat", "chat.turn.finished", message="hello") is True
    output = stream.getvalue()
    assert output.count("chat.turn.finished") == 1
    assert output.count("hello") == 1
    assert len([line for line in output.splitlines() if line]) == 1

    logger = get_logger("chat")
    assert isinstance(logger, ComponentLogger)
    assert logging.getLogger("chat").handlers == []
    assert logger.info("hello from component") is True
    output = stream.getvalue()
    assert output.count("hello from component") == 1
    assert len([line for line in output.splitlines() if line]) == 2
    assert runtime.failure_count == 0


def test_configure_logging_replaces_previous_runtime_and_clears_handlers() -> None:
    first_stream = io.StringIO()
    second_stream = io.StringIO()
    configure_logging(LoggingRuntimeConfig(stream=first_stream))
    root = logging.getLogger()
    root.addHandler(logging.StreamHandler(io.StringIO()))
    assert len(root.handlers) == 2

    configure_logging(LoggingRuntimeConfig(stream=second_stream))
    assert len(root.handlers) == 1
    assert emit("chat", "chat.turn.started") is True
    assert first_stream.getvalue() == ""
    assert second_stream.getvalue().count("chat.turn.started") == 1


def test_uvicorn_loggers_are_isolated_and_emitted_once() -> None:
    removed_buffer = io.StringIO()
    old_handler = logging.StreamHandler(removed_buffer)
    uvicorn_access = logging.getLogger("uvicorn.access")
    uvicorn_access.addHandler(old_handler)
    uvicorn_access.propagate = False

    stream = io.StringIO()
    configure_logging(LoggingRuntimeConfig(level="info", stream=stream))

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        assert logger.handlers == []
        assert logger.propagate is True

    logging.getLogger("uvicorn.error").warning("uvicorn-warning-marker")
    logging.getLogger("uvicorn.access").info("uvicorn-access-marker")

    output = stream.getvalue()
    assert removed_buffer.getvalue() == ""
    assert output.count("uvicorn-warning-marker") == 1
    assert output.count("uvicorn-access-marker") == 1
    assert output.count("uvicorn.error.log") == 1
    assert output.count("uvicorn.access.log") == 1
    lines = [line for line in output.splitlines() if line]
    assert len(lines) == 2


def test_level_filtering_component_and_third_party_overrides() -> None:
    stream = io.StringIO()
    runtime = configure_logging(
        LoggingRuntimeConfig(
            level="warning",
            debug=True,
            component_levels={"chat": "debug"},
            third_party_levels={"aiosqlite": "debug"},
            stream=stream,
        )
    )

    assert runtime.base_level == LogLevel.WARNING
    assert runtime.is_enabled("chat", LogLevel.DEBUG) is True
    assert runtime.is_enabled("other", LogLevel.INFO) is False
    assert logging.getLogger("aiosqlite").level == logging.DEBUG

    assert emit("other", "evt.info", level="info") is False
    assert emit("chat", "evt.debug", level="debug") is True
    assert emit("other", "evt.warning", level="warning") is True

    output = stream.getvalue()
    assert "evt.info" not in output
    assert output.count("evt.debug") == 1
    assert output.count("evt.warning") == 1

    debug_stream = io.StringIO()
    debug_runtime = configure_logging(
        LoggingRuntimeConfig(debug=True, stream=debug_stream)
    )
    assert debug_runtime.base_level == LogLevel.DEBUG
    assert emit("other", "evt.debug", level="debug") is True
    assert debug_stream.getvalue().count("evt.debug") == 1

    assert logging.getLogger("chat").level == logging.NOTSET

    aiosqlite_stream = io.StringIO()
    aiosqlite_runtime = configure_logging(
        LoggingRuntimeConfig(level="debug", stream=aiosqlite_stream)
    )
    assert logging.getLogger("aiosqlite").level == logging.WARNING
    assert aiosqlite_runtime.is_enabled("aiosqlite", LogLevel.INFO) is False
    assert aiosqlite_runtime.is_enabled("aiosqlite", LogLevel.WARNING) is True


def test_get_logger_level_methods_respect_runtime_thresholds() -> None:
    stream = io.StringIO()
    configure_logging(
        LoggingRuntimeConfig(
            level="info",
            component_levels={"chat": "debug"},
            stream=stream,
        )
    )
    logger = get_logger("chat")
    assert logger.debug("debug-detail") is True
    assert logger.info("chat.turn.started") is True
    assert get_logger("other").debug("other-debug") is False

    output = stream.getvalue()
    assert output.count("debug-detail") == 1
    assert output.count("chat.turn.started") == 1
    assert "other-debug" not in output


def test_json_format_emits_one_json_line() -> None:
    stream = io.StringIO()
    configure_logging(
        LoggingRuntimeConfig(format="json", stream=stream, level="info")
    )
    assert emit("chat", "chat.turn.finished", fields={"count": 3}) is True
    line = stream.getvalue().strip()
    assert "\n" not in line
    data = json.loads(line)
    assert data["event"] == "chat.turn.finished"
    assert data["component"] == "chat"
    assert data["level"] == "info"
    assert data["fields"]["count"] == 3


def test_file_rotation_and_posix_permissions(tmp_path: Path) -> None:
    log_path = tmp_path / "logs" / "nested" / "server.log"
    stream = io.StringIO()
    configure_logging(
        LoggingRuntimeConfig(
            level="info",
            stream=stream,
            file=log_path,
            max_bytes=200,
            backup_count=2,
        )
    )

    for index in range(20):
        assert (
            emit(
                "chat",
                "chat.turn.finished",
                fields={"index": index, "payload": "x" * 80},
            )
            is True
        )

    assert shutdown_logging(timeout=2.0) is True
    assert log_path.is_file()
    assert stream.getvalue().count("chat.turn.finished") == 20

    backups = sorted(log_path.parent.glob("server.log.*"))
    assert 1 <= len(backups) <= 2
    combined = log_path.read_text(encoding="utf-8") + "".join(
        backup.read_text(encoding="utf-8") for backup in backups
    )
    assert "chat.turn.finished" in combined

    if os.name == "posix":
        assert stat.S_IMODE(log_path.stat().st_mode) == 0o600
        for backup in backups:
            assert stat.S_IMODE(backup.stat().st_mode) == 0o600
        assert stat.S_IMODE(log_path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(log_path.parent.parent.stat().st_mode) == 0o700


def test_secure_file_handler_posix_open_branch_creates_private_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import pda_logging.runtime as runtime_module
    from pda_logging.runtime import _SecureRotatingFileHandler

    class _PosixOsProxy:
        name = "posix"

        def __getattr__(self, attribute: str) -> Any:
            return getattr(os, attribute)

    log_path = tmp_path / "posix-branch.log"
    monkeypatch.setattr(runtime_module, "os", _PosixOsProxy())
    handler = _SecureRotatingFileHandler(
        log_path,
        max_bytes=1024,
        backup_count=1,
    )
    try:
        handler.emit(
            logging.makeLogRecord(
                {"msg": "posix-branch-line", "levelno": logging.INFO}
            )
        )
    finally:
        handler.close()
    assert log_path.is_file()
    assert "posix-branch-line" in log_path.read_text(encoding="utf-8")


def test_shutdown_logging_flushes_file_within_timeout(tmp_path: Path) -> None:
    log_path = tmp_path / "runtime.log"
    stream = io.StringIO()
    runtime = configure_logging(
        LoggingRuntimeConfig(stream=stream, file=log_path)
    )

    for _ in range(5):
        assert emit("chat", "chat.turn.finished") is True

    assert runtime.flush(timeout=2.0) is True
    assert log_path.read_text(encoding="utf-8").count(
        "chat.turn.finished"
    ) == 5
    assert shutdown_logging(timeout=2.0) is True
    assert runtime.closed is True
    assert logging.getLogger().handlers == []
    assert emit("chat", "chat.after.shutdown") is False
    assert shutdown_logging(timeout=2.0) is True


def test_sampling_never_drops_error_audit_or_terminal_events() -> None:
    stream = io.StringIO()
    configure_logging(
        LoggingRuntimeConfig(sampling=0.0, stream=stream, level="trace")
    )

    assert emit("chat", "chat.delta", level="info") is False
    assert emit("chat", "chat.failed", level="error") is True
    assert emit("audit", "audit.auth.login", level="info") is True
    assert emit("chat", "audit.auth.login", level="info") is True
    assert (
        emit("chat", "chat.turn.completed", level="info", terminal=True)
        is True
    )

    output = stream.getvalue()
    assert "chat.delta" not in output
    assert output.count("chat.failed") == 1
    assert output.count("audit.auth.login") == 2
    assert output.count("chat.turn.completed") == 1

    full_stream = io.StringIO()
    configure_logging(
        LoggingRuntimeConfig(sampling=1.0, stream=full_stream)
    )
    assert emit("chat", "chat.delta", level="info") is True
    assert full_stream.getvalue().count("chat.delta") == 1

    values = iter([0.4, 0.6])
    deterministic_stream = io.StringIO()
    configure_logging(
        LoggingRuntimeConfig(
            sampling=0.5,
            stream=deterministic_stream,
        ),
        rng=lambda: next(values),
    )
    assert emit("chat", "evt.first", level="info") is True
    assert emit("chat", "evt.second", level="info") is False
    assert deterministic_stream.getvalue().count("evt.first") == 1
    assert "evt.second" not in deterministic_stream.getvalue()


def test_bounded_async_sink_drops_without_blocking() -> None:
    sink = _BlockingSink()
    async_sink = BoundedAsyncSink(sink, maxsize=1)

    assert async_sink.write("first") is True
    assert sink.started.wait(1.0)
    assert async_sink.write("second") is True

    started = time.monotonic()
    assert async_sink.write("third") is False
    assert time.monotonic() - started < 0.5
    assert async_sink.dropped_count == 1

    sink.release.set()
    assert async_sink.close(timeout=2.0) is True
    assert async_sink.pending == 0
    assert sink.items == ["first", "second"]


def test_bounded_async_sink_isolates_worker_failures() -> None:
    async_sink = BoundedAsyncSink(_FailingSink(), maxsize=4)
    assert async_sink.write("item") is True
    assert async_sink.close(timeout=2.0) is True
    assert async_sink.failure_count == 1


def test_safe_sink_isolates_failures_and_emits_single_fallback() -> None:
    fallback = io.StringIO()
    failing = _FailingSink()
    safe = SafeSink(failing, fallback=fallback)
    envelope = make_envelope(
        component="chat",
        event="chat.turn.finished",
    )

    assert safe.write(envelope) is False
    assert safe.failure_count == 1
    assert failing.calls == 1
    output = fallback.getvalue()
    assert output.count("reason=logging_sink_failed") == 1
    assert "event=chat.turn.finished" in output
    assert "component=chat" in output

    assert safe.write(envelope) is False
    assert safe.failure_count == 2
    assert failing.calls == 2
    assert fallback.getvalue().count("reason=logging_sink_failed") == 2


def test_runtime_isolates_extra_sink_failure_with_fallback() -> None:
    stream = io.StringIO()
    runtime = configure_logging(
        LoggingRuntimeConfig(stream=stream, extra_sinks=[_FailingSink()])
    )
    assert emit("chat", "chat.turn.finished") is True
    assert runtime.failure_count == 1
    output = stream.getvalue()
    assert "reason=logging_sink_failed" in output
    assert "event=chat.turn.finished" in output
    assert "component=chat" in output


def test_emit_once_emits_exactly_once_under_concurrency() -> None:
    stream = io.StringIO()
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=stream, extra_sinks=[capture])
    )
    trace = {
        "trace_id": "trace-0001",
        "turn_id": "turn-0001",
        "job_id": "job-0001",
        "tool_call_id": "call-0001",
    }

    def call(_: int) -> bool:
        return emit_once(
            "chat",
            "chat.turn.completed",
            trace=trace,
            terminal=True,
            outcome="ok",
        )

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(call, range(32)))

    assert sum(1 for result in results if result) == 1
    assert len(capture.find(event="chat.turn.completed")) == 1
    assert stream.getvalue().count("chat.turn.completed") == 1

    assert (
        emit_once(
            "chat",
            "chat.turn.completed",
            dedup_key="explicit-key",
            trace=trace,
            terminal=True,
        )
        is True
    )
    assert (
        emit_once(
            "chat",
            "chat.turn.completed",
            dedup_key="explicit-key",
            trace=trace,
            terminal=True,
        )
        is False
    )

    other_trace = dict(trace, trace_id="trace-0002")
    assert (
        emit_once(
            "chat",
            "chat.turn.completed",
            trace=other_trace,
            terminal=True,
        )
        is True
    )
    assert len(capture.find(event="chat.turn.completed")) == 3


def test_emit_once_is_reentrancy_safe() -> None:
    capture = MemoryCaptureSink()
    trace = {"trace_id": "trace-reentrant", "turn_id": "turn-reentrant"}

    class _ReentrantSink:
        def __init__(self) -> None:
            self.calls = 0

        def write(self, envelope: Any) -> None:
            self.calls += 1
            if envelope.event == "chat.reentrant":
                emit_once(
                    "chat",
                    "chat.reentrant",
                    trace=trace,
                    terminal=True,
                )

    reentrant = _ReentrantSink()
    configure_logging(
        LoggingRuntimeConfig(
            stream=io.StringIO(),
            extra_sinks=[reentrant, capture],
        )
    )

    assert (
        emit_once(
            "chat",
            "chat.reentrant",
            trace=trace,
            terminal=True,
        )
        is True
    )
    assert reentrant.calls == 1
    assert len(capture.find(event="chat.reentrant")) == 1


def test_emit_once_traceless_calls_without_dedup_key_are_not_collapsed() -> None:
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )

    assert (
        emit_once("chat", "chat.turn.completed", terminal=True) is True
    )
    assert (
        emit_once("chat", "chat.turn.completed", terminal=True) is True
    )
    assert len(capture.find(event="chat.turn.completed")) == 2


def test_emit_once_does_not_claim_dedup_key_when_sampled_out() -> None:
    capture = MemoryCaptureSink()
    values = iter([0.9, 0.1])
    configure_logging(
        LoggingRuntimeConfig(
            sampling=0.5,
            stream=io.StringIO(),
            extra_sinks=[capture],
        ),
        rng=lambda: next(values),
    )

    assert (
        emit_once(
            "chat",
            "chat.delta",
            dedup_key="sampled-key",
            level="info",
        )
        is False
    )
    assert (
        emit_once(
            "chat",
            "chat.delta",
            dedup_key="sampled-key",
            level="info",
        )
        is True
    )
    assert len(capture.find(event="chat.delta")) == 1


def test_shutdown_logging_returns_false_promptly_for_blocked_writer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started = threading.Event()
    release = threading.Event()

    class _BlockingFileSink:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def write_line(self, line: str) -> None:
            started.set()
            release.wait(5.0)

        def close(self) -> None:
            pass

    monkeypatch.setattr(
        "pda_logging.runtime._FileLineSink",
        _BlockingFileSink,
    )
    runtime = configure_logging(
        LoggingRuntimeConfig(
            stream=io.StringIO(),
            file=tmp_path / "blocked.log",
        )
    )
    assert emit("chat", "chat.turn.finished") is True
    assert started.wait(1.0)

    try:
        started_at = time.monotonic()
        assert shutdown_logging(timeout=0.15) is False
        assert time.monotonic() - started_at < 1.0
    finally:
        release.set()

    worker = runtime._async_sinks[0]._thread
    worker.join(timeout=2.0)
    assert not worker.is_alive()


def test_component_logger_attaches_current_trace_and_adds_no_handlers() -> None:
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )
    logger = get_logger("chat")
    assert logging.getLogger("chat").handlers == []

    with trace_scope(start_trace(turn_id="turn-0001")):
        assert logger.info("hello") is True
        assert (
            logger.emit(
                "chat.turn.finished",
                fields={"count": 2},
            )
            is True
        )
        assert (
            logger.emit_once("chat.turn.completed", terminal=True) is True
        )

    events = capture.events
    assert len(events) == 3
    assert events[0].component == "chat"
    assert events[0].event == "chat.log"
    assert events[0].message == "hello"
    assert events[0].trace is not None
    assert events[0].trace.get("turn_id") == "turn-0001"
    assert events[1].event == "chat.turn.finished"
    assert events[1].fields["count"] == 2
    assert events[2].event == "chat.turn.completed"
    assert isinstance(get_logger("chat"), ComponentLogger)


def test_runtime_config_is_frozen_and_validates_inputs() -> None:
    config = LoggingRuntimeConfig(level="debug")
    assert config.level == LogLevel.DEBUG
    field_name = "debug"
    with pytest.raises(FrozenInstanceError):
        setattr(config, field_name, True)

    with pytest.raises(ValueError):
        LoggingRuntimeConfig(sampling=1.5)
    bad_format: Any = "xml"
    with pytest.raises(ValueError):
        LoggingRuntimeConfig(format=bad_format)
    with pytest.raises(ValueError):
        LoggingRuntimeConfig(timezone="Not/AZone")
    with pytest.raises(ValueError):
        LoggingRuntimeConfig(max_bytes=0)
    normalized = LoggingRuntimeConfig(component_levels={"chat": "verbose"})
    assert normalized.component_levels["chat"] == LogLevel.INFO


def test_explicit_trace_carrier_is_accepted() -> None:
    capture = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(stream=io.StringIO(), extra_sinks=[capture])
    )
    carrier = TraceCarrier(trace_id="trace-explicit", span_id="span-explicit")
    assert (
        emit(
            "chat",
            "chat.turn.started",
            trace=carrier,
        )
        is True
    )
    event = capture.events[0]
    assert event.trace is not None
    assert event.trace.get("trace_id") == "trace-explicit"
