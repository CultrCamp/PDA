"""Logging runtime initialization, levels, rotation, sampling and isolation (LOG-07).

This module is standard-library only and depends only on the logging core
(``pda_logging.schema``, ``pda_logging.context``, ``pda_logging.formatters``
and ``pda_logging.redaction``). It owns the process-wide logging runtime:

* :func:`configure_logging` installs a single root handler chain wrapped in
  :class:`~pda_logging.formatters.SafeFormatter`, clears duplicate root
  handlers, and isolates the ``uvicorn``, ``uvicorn.error`` and
  ``uvicorn.access`` loggers so their events propagate through the same
  envelope/formatter without duplicate output.
* Noise suppression: ``aiosqlite`` defaults to ``warning`` and above, and
  WebSocket keepalive / ping / pong frame records on ``uvicorn.error`` are
  demoted to ``trace`` so they are hidden at ``info``/``debug`` but still
  observable when ``trace`` is explicitly enabled.
* :func:`shutdown_logging` drains bounded asynchronous writers within a
  timeout, closes file handles and removes the installed root handler.
* :func:`emit` and :func:`emit_once` build :class:`EventEnvelope` events,
  attach the current trace context, apply level and sampling filters, and
  dispatch through the configured sinks. ``emit_once`` suppresses duplicate
  terminal events under re-entrancy, duplicate completion and cancellation
  races using a bounded, thread-safe dedup key set that is separate from audit
  recovery deduplication keys. Calls with no explicit ``dedup_key`` and no
  trace identity (``trace_id``/``turn_id``/``job_id``/``tool_call_id``) are
  never deduplicated against each other.

Logging failures never propagate into request, tool or LLM execution paths.
Sink failures are isolated by :class:`SafeSink` and counted; formatter
failures are isolated by ``SafeFormatter``. A full async writer queue drops
without blocking the caller and increments ``dropped_count``.

File output uses a secure rotating file handler: on POSIX the log file and its
rotated backups are ``0600`` and newly created parent directories are ``0700``;
on Windows inherited NTFS ACLs are used.
"""

from __future__ import annotations

import logging
import logging.handlers
import math
import os
import queue
import random
import re
import sys
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, TextIO
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pda_logging.context import TraceCarrier, get_trace_dict
from pda_logging.formatters import (
    ConsoleFormatter,
    ConsoleLayout,
    JsonFormatter,
    SafeFormatter,
)
from pda_logging.redaction import (
    classify_exception,
    enforce_field_length,
    redact_sensitive_text,
    sanitize_control_chars,
    sanitize_fields,
)
from pda_logging.schema import (
    EventEnvelope,
    LogLevel,
    format_utc_timestamp,
    normalize_level,
    parse_level,
)

__all__ = [
    "DEBUG_LEVEL_NUM",
    "ERROR_LEVEL_NUM",
    "INFO_LEVEL_NUM",
    "TRACE_LEVEL_NUM",
    "WARNING_LEVEL_NUM",
    "BoundedAsyncSink",
    "ComponentLogger",
    "LogSink",
    "LoggingRuntime",
    "LoggingRuntimeConfig",
    "SafeSink",
    "WebSocketKeepaliveFilter",
    "configure_logging",
    "emit",
    "emit_once",
    "get_logger",
    "install_websocket_keepalive_filter",
    "is_websocket_keepalive_or_ping_pong",
    "shutdown_logging",
]

TRACE_LEVEL_NUM = 5
DEBUG_LEVEL_NUM = 10
INFO_LEVEL_NUM = 20
WARNING_LEVEL_NUM = 30
ERROR_LEVEL_NUM = 40

logging.addLevelName(TRACE_LEVEL_NUM, "TRACE")
logging.addLevelName(DEBUG_LEVEL_NUM, "DEBUG")
logging.addLevelName(INFO_LEVEL_NUM, "INFO")
logging.addLevelName(WARNING_LEVEL_NUM, "WARNING")
logging.addLevelName(ERROR_LEVEL_NUM, "ERROR")

_LEVEL_NUMBERS: dict[LogLevel, int] = {
    LogLevel.TRACE: TRACE_LEVEL_NUM,
    LogLevel.DEBUG: DEBUG_LEVEL_NUM,
    LogLevel.INFO: INFO_LEVEL_NUM,
    LogLevel.WARNING: WARNING_LEVEL_NUM,
    LogLevel.ERROR: ERROR_LEVEL_NUM,
}

_SAMPLING_OFF = "off"
_SINK_FAILED_REASON = "logging_sink_failed"
_DEFAULT_AIOSQLITE_LEVEL = LogLevel.WARNING
_UVICORN_LOGGERS: tuple[str, ...] = ("uvicorn", "uvicorn.error", "uvicorn.access")
_WEBSOCKET_KEEPALIVE_LOGGER = "uvicorn.error"
_WEBSOCKET_CONTROL_FRAME = re.compile(r"^[<>] (?:PING|PONG)\b")
_WEBSOCKET_KEEPALIVE_FRAME = re.compile(
    r"""^[<>] (?:TEXT|BINARY|CONT)\b.*["']type["']\s*:\s*["']keepalive["']"""
)
_WEBSOCKET_KEEPALIVE_STATUS = re.compile(r"\bkeepalive (?:ping|pong)\b")
_SENTINEL = object()


def is_websocket_keepalive_or_ping_pong(message: str) -> bool:
    """Return whether ``message`` is a WebSocket keepalive or ping/pong log."""

    return bool(
        _WEBSOCKET_CONTROL_FRAME.match(message)
        or _WEBSOCKET_KEEPALIVE_FRAME.match(message)
        or _WEBSOCKET_KEEPALIVE_STATUS.search(message)
    )


class WebSocketKeepaliveFilter(logging.Filter):
    """Demote WebSocket keepalive and ping/pong frame logs to ``trace``.

    ``uvicorn.error`` logs every keepalive and ping/pong frame at ``debug`` or
    ``info``. Those records are lowered to ``trace`` so they never appear at
    ``info`` or ``debug``; they remain observable when the logger threshold is
    explicitly set to ``trace``. Records at ``warning`` and above are left
    untouched so real handshake or transport failures are never suppressed.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= WARNING_LEVEL_NUM:
            return True
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - never break logging on bad args
            return True
        if not is_websocket_keepalive_or_ping_pong(message):
            return True
        record.levelno = TRACE_LEVEL_NUM
        record.levelname = "TRACE"
        return (
            record.levelno
            >= logging.getLogger(record.name).getEffectiveLevel()
        )


def install_websocket_keepalive_filter() -> None:
    """Install the keepalive demotion filter on ``uvicorn.error`` once."""

    logger = logging.getLogger(_WEBSOCKET_KEEPALIVE_LOGGER)
    if not any(isinstance(item, WebSocketKeepaliveFilter) for item in logger.filters):
        logger.addFilter(WebSocketKeepaliveFilter())


class LogSink(Protocol):
    """Minimal sink contract accepted by :class:`SafeSink` and the runtime."""

    def write(self, envelope: EventEnvelope) -> None:
        """Write one structured event envelope."""


def _require_bool(name: str, value: object) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{name} must be a boolean")
    return value


def _require_int(name: str, value: object, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _require_timeout(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a non-negative finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0:
        raise ValueError(f"{name} must be a non-negative finite number")
    return numeric


def _normalize_level_mapping(
    name: str,
    value: Mapping[str, LogLevel | str],
) -> dict[str, LogLevel]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping")
    normalized: dict[str, LogLevel] = {}
    for key, raw_level in value.items():
        if not isinstance(key, str) or not key.strip():
            raise ValueError(f"{name} keys must be non-empty strings")
        normalized[key] = normalize_level(raw_level, default=LogLevel.INFO)
    return normalized


def _validate_timezone(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError("timezone must be a non-empty IANA name or None")
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"unknown timezone: {value!r}") from None
    return value


@dataclass(frozen=True, slots=True)
class LoggingRuntimeConfig:
    """Frozen runtime configuration with plain standard-library types.

    ``level`` is the explicit base level. When it is ``None`` the base level
    is ``debug`` if ``debug=True``, otherwise ``info``. An explicit ``level``
    always wins over ``debug``. ``component_levels`` and
    ``third_party_levels`` override thresholds for matching component names
    or logger names (exact match or dotted prefix). ``aiosqlite`` defaults to
    ``warning`` unless explicitly overridden.

    ``sampling`` is either ``"off"`` (emit everything) or a float in
    ``0.0..1.0``. Error events, ``audit`` component/``audit.*`` events and
    events with ``terminal=True`` are never sampled out. ``rng`` optionally
    injects a deterministic random source for tests.

    ``stream`` injects the console stream (for tests or embedding); ``None``
    uses the current ``sys.stderr``. ``extra_sinks`` receive structured
    envelopes after the built-in console/file sinks.

    ``dedup_max_size`` is the FIFO bound of the in-memory ``emit_once`` dedup
    key set. The oldest keys are evicted first, so deduplication is bounded
    memory and best effort: an evicted key may be claimed again.
    """

    level: LogLevel | str | None = None
    debug: bool = False
    component_levels: Mapping[str, LogLevel | str] = field(default_factory=dict)
    third_party_levels: Mapping[str, LogLevel | str] = field(
        default_factory=dict
    )
    format: Literal["console", "json"] = "console"
    timezone: str | None = None
    file: str | Path | None = None
    max_bytes: int = 10_485_760
    backup_count: int = 5
    max_field_length: int = 2048
    max_line_bytes: int = 16384
    sampling: Literal["off"] | float = "off"
    queue_maxsize: int = 1024
    shutdown_timeout_seconds: float = 2.0
    stream: TextIO | None = None
    extra_sinks: Sequence[LogSink] = ()
    rng: Callable[[], float] | None = None
    dedup_max_size: int = 10_000

    def __post_init__(self) -> None:
        _require_bool("debug", self.debug)
        if self.level is not None:
            default = LogLevel.DEBUG if self.debug else LogLevel.INFO
            object.__setattr__(
                self,
                "level",
                normalize_level(self.level, default=default),
            )

        object.__setattr__(
            self,
            "component_levels",
            _normalize_level_mapping(
                "component_levels",
                self.component_levels,
            ),
        )
        object.__setattr__(
            self,
            "third_party_levels",
            _normalize_level_mapping(
                "third_party_levels",
                self.third_party_levels,
            ),
        )

        if self.format not in ("console", "json"):
            raise ValueError("format must be 'console' or 'json'")
        object.__setattr__(self, "timezone", _validate_timezone(self.timezone))

        file_value = self.file
        if isinstance(file_value, str) and not file_value.strip():
            file_value = None
        if file_value is not None and not isinstance(file_value, (str, Path)):
            raise TypeError("file must be a string, Path, or None")
        object.__setattr__(self, "file", file_value)

        _require_int("max_bytes", self.max_bytes, minimum=1)
        _require_int("backup_count", self.backup_count, minimum=0)
        _require_int("max_field_length", self.max_field_length, minimum=1)
        _require_int("max_line_bytes", self.max_line_bytes, minimum=1)
        _require_int("queue_maxsize", self.queue_maxsize, minimum=1)
        _require_int("dedup_max_size", self.dedup_max_size, minimum=1)
        object.__setattr__(
            self,
            "shutdown_timeout_seconds",
            _require_timeout(
                "shutdown_timeout_seconds",
                self.shutdown_timeout_seconds,
            ),
        )

        sampling = self.sampling
        if isinstance(sampling, bool):
            raise TypeError("sampling must be 'off' or a number in 0.0..1.0")
        if isinstance(sampling, str):
            if sampling != _SAMPLING_OFF:
                raise ValueError(
                    "sampling must be 'off' or a number in 0.0..1.0"
                )
        elif isinstance(sampling, (int, float)):
            numeric = float(sampling)
            if not math.isfinite(numeric) or not 0.0 <= numeric <= 1.0:
                raise ValueError(
                    "sampling must be 'off' or a number in 0.0..1.0"
                )
            object.__setattr__(self, "sampling", numeric)
        else:
            raise TypeError("sampling must be 'off' or a number in 0.0..1.0")

        if isinstance(self.extra_sinks, (str, bytes)):
            raise TypeError("extra_sinks must be a sequence of sinks")
        object.__setattr__(self, "extra_sinks", tuple(self.extra_sinks))
        if self.rng is not None and not callable(self.rng):
            raise TypeError("rng must be callable or None")
        if self.stream is not None and not hasattr(self.stream, "write"):
            raise TypeError("stream must be a writable text stream or None")


def _lookup_level_override(
    mapping: Mapping[str, LogLevel | str],
    name: str,
) -> LogLevel | None:
    if name in mapping:
        return normalize_level(mapping[name], default=LogLevel.INFO)
    parts = name.split(".")
    for index in range(len(parts) - 1, 0, -1):
        prefix = ".".join(parts[:index])
        if prefix in mapping:
            return normalize_level(mapping[prefix], default=LogLevel.INFO)
    return None


def _safe_token(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        return "unknown"
    safe = sanitize_control_chars(redact_sensitive_text(value))
    return enforce_field_length(safe, 512) or "unknown"


def _fallback_line(envelope: object) -> str:
    event = "unknown"
    component = "unknown"
    try:
        if isinstance(envelope, EventEnvelope):
            event = _safe_token(envelope.event)
            component = _safe_token(envelope.component)
        elif isinstance(envelope, Mapping):
            event = _safe_token(envelope.get("event"))
            component = _safe_token(envelope.get("component"))
    except Exception:  # noqa: BLE001 - fallback must never raise
        return f"event=unknown component=unknown reason={_SINK_FAILED_REASON}"
    return (
        f"event={event} component={component} "
        f"reason={_SINK_FAILED_REASON}"
    )


class SafeSink:
    """Wrap any sink and isolate write failures from the caller.

    A failed write never propagates. It increments a thread-safe
    :attr:`failure_count` and emits one non-recursive safe fallback line
    ``event=... component=... reason=logging_sink_failed`` to ``fallback``
    (a writable stream or callable accepting the line). The fallback path
    writes directly to ``fallback`` and never recurses through the wrapped
    sink on that failure, so a failing sink cannot create a logging loop.
    """

    def __init__(
        self,
        sink: Any,
        fallback: Callable[[str], Any] | TextIO | None = None,
    ) -> None:
        self._sink = sink
        self._fallback = fallback
        self._lock = threading.Lock()
        self._failure_count = 0

    @property
    def sink(self) -> Any:
        return self._sink

    @property
    def failure_count(self) -> int:
        with self._lock:
            return self._failure_count

    def _record_failure(self) -> None:
        with self._lock:
            self._failure_count += 1

    def _invoke_write(self, payload: Any) -> None:
        writer = getattr(self._sink, "write", None)
        if callable(writer):
            writer(payload)
            return
        emitter = getattr(self._sink, "emit", None)
        if callable(emitter):
            emitter(payload)
            return
        if callable(self._sink):
            self._sink(payload)
            return
        raise TypeError("wrapped sink must provide write/emit or be callable")

    def _write_fallback(self, line: str) -> None:
        target: object = self._fallback
        if target is None:
            target = sys.stderr
        try:
            if callable(target):
                target(line)
                return
            writer = getattr(target, "write", None)
            if callable(writer):
                writer(line + "\n")
                flush = getattr(target, "flush", None)
                if callable(flush):
                    flush()
        except Exception:  # noqa: BLE001 - fallback must never raise
            try:
                sys.stderr.write(line + "\n")
            except Exception:  # noqa: BLE001 - last resort
                return

    def _run(self, action: Callable[[], None], envelope: object) -> bool:
        try:
            action()
        except Exception:  # noqa: BLE001 - isolate all sink failures
            self._record_failure()
            self._write_fallback(_fallback_line(envelope))
            return False
        return True

    def write(self, envelope: EventEnvelope | Mapping[str, Any]) -> bool:
        """Write an envelope to the wrapped sink, returning success."""

        return self._run(lambda: self._invoke_write(envelope), envelope)

    def write_line(
        self,
        line: str,
        envelope: EventEnvelope | Mapping[str, Any],
    ) -> bool:
        """Write an already formatted line to a line-oriented sink."""

        def action() -> None:
            writer = getattr(self._sink, "write_line", None)
            if callable(writer):
                writer(line)
                return
            self._invoke_write(line)

        return self._run(action, envelope)


@dataclass(frozen=True, slots=True)
class _LineItem:
    line: str
    envelope: EventEnvelope | Mapping[str, Any]


class BoundedAsyncSink:
    """Bounded, non-blocking background writer queue around a sink.

    ``write`` and ``write_line`` use ``put_nowait`` and never block the
    caller. When the bounded queue is full the item is dropped and
    :attr:`dropped_count` is incremented. A daemon worker thread drains the
    queue in order. Sink exceptions inside the worker are isolated and counted
    in :attr:`failure_count`. :meth:`close` signals shutdown, waits for queued
    items to drain within ``timeout``, and stops the worker.
    """

    def __init__(
        self,
        sink: Any,
        maxsize: int | None = None,
        *,
        queue_maxsize: int | None = None,
        name: str = "pda-logging-writer",
    ) -> None:
        if maxsize is None:
            maxsize = queue_maxsize if queue_maxsize is not None else 1024
        self._maxsize = _require_int("maxsize", maxsize, minimum=1)
        self._sink = sink
        self._queue: queue.Queue[Any] = queue.Queue(maxsize=self._maxsize)
        self._state_lock = threading.Lock()
        self._count_lock = threading.Lock()
        self._pending_cond = threading.Condition()
        self._pending = 0
        self._dropped_count = 0
        self._failure_count = 0
        self._closed = False
        self._thread = threading.Thread(
            target=self._run,
            name=name,
            daemon=True,
        )
        self._thread.start()

    @property
    def maxsize(self) -> int:
        return self._maxsize

    @property
    def dropped_count(self) -> int:
        with self._count_lock:
            return self._dropped_count

    @property
    def failure_count(self) -> int:
        with self._count_lock:
            return self._failure_count

    @property
    def pending(self) -> int:
        with self._pending_cond:
            return self._pending

    @property
    def closed(self) -> bool:
        with self._state_lock:
            return self._closed

    def _record_drop(self) -> None:
        with self._count_lock:
            self._dropped_count += 1

    def _record_failure(self) -> None:
        with self._count_lock:
            self._failure_count += 1

    def _invoke_write(self, item: Any) -> None:
        writer = getattr(self._sink, "write", None)
        if callable(writer):
            writer(item)
            return
        emitter = getattr(self._sink, "emit", None)
        if callable(emitter):
            emitter(item)
            return
        if callable(self._sink):
            self._sink(item)
            return
        raise TypeError("wrapped sink must provide write/emit or be callable")

    def _enqueue(self, item: Any) -> bool:
        with self._state_lock:
            if self._closed:
                return False
            try:
                self._queue.put_nowait(item)
            except queue.Full:
                self._record_drop()
                return False
            with self._pending_cond:
                self._pending += 1
            return True

    def write(self, item: Any) -> bool:
        """Enqueue an item without blocking; returns False when dropped."""

        return self._enqueue(item)

    def write_line(
        self,
        line: str,
        envelope: EventEnvelope | Mapping[str, Any],
    ) -> bool:
        """Enqueue a formatted line for a line-oriented sink."""

        return self._enqueue(_LineItem(line=line, envelope=envelope))

    def _run(self) -> None:
        while True:
            try:
                item = self._queue.get(timeout=0.05)
            except queue.Empty:
                if self.closed:
                    return
                continue
            if item is _SENTINEL:
                self._queue.task_done()
                return
            try:
                try:
                    if isinstance(item, _LineItem):
                        writer = getattr(self._sink, "write_line", None)
                        if callable(writer):
                            writer(item.line, item.envelope)
                        else:
                            self._invoke_write(item.line)
                    else:
                        self._invoke_write(item)
                except Exception:  # noqa: BLE001 - isolate worker failures
                    self._record_failure()
            finally:
                self._queue.task_done()
                with self._pending_cond:
                    self._pending -= 1
                    self._pending_cond.notify_all()

    def _wait_pending(self, deadline: float | None) -> bool:
        with self._pending_cond:
            while self._pending > 0:
                if deadline is None:
                    self._pending_cond.wait()
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._pending_cond.wait(remaining)
            return True

    def flush(self, timeout: float | None = None) -> bool:
        """Wait for queued items to drain within ``timeout`` seconds."""

        deadline = None if timeout is None else time.monotonic() + max(
            0.0,
            float(timeout),
        )
        return self._wait_pending(deadline)

    def close(self, timeout: float | None = None) -> bool:
        """Stop the worker after draining within ``timeout`` seconds."""

        deadline = None if timeout is None else time.monotonic() + max(
            0.0,
            float(timeout),
        )
        with self._state_lock:
            self._closed = True
        drained = self._wait_pending(deadline)
        if drained:
            try:
                self._queue.put_nowait(_SENTINEL)
            except queue.Full:
                pass
        if self._thread.is_alive():
            remaining = (
                None
                if deadline is None
                else max(0.0, deadline - time.monotonic())
            )
            self._thread.join(remaining)
        return drained and not self._thread.is_alive()

    def shutdown(self, timeout: float | None = None) -> bool:
        """Alias for :meth:`close`."""

        return self.close(timeout)


def _ensure_private_parent(path: Path) -> None:
    if os.name != "posix":
        path.mkdir(parents=True, exist_ok=True)
        return
    missing: list[Path] = []
    current = path
    while not current.exists():
        missing.append(current)
        parent = current.parent
        if parent == current:
            break
        current = parent
    for directory in reversed(missing):
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            continue
        except OSError:
            continue
        try:
            os.chmod(directory, 0o700)
        except OSError:
            pass


def _chmod_private(path: Path) -> None:
    if os.name != "posix":
        return
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class _SecureRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """Rotating file handler enforcing private POSIX permissions."""

    def __init__(
        self,
        filename: str | Path,
        *,
        max_bytes: int,
        backup_count: int,
    ) -> None:
        path = Path(filename)
        _ensure_private_parent(path.parent)
        super().__init__(
            str(path),
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
            delay=False,
        )
        _chmod_private(Path(self.baseFilename))

    def _open(self) -> Any:
        path = Path(self.baseFilename)
        _ensure_private_parent(path.parent)
        if os.name != "posix":
            stream = super()._open()
            _chmod_private(path)
            return stream
        # Create the log file atomically with 0600 so a new file is never
        # briefly world-readable before a separate chmod.
        fd = os.open(
            self.baseFilename,
            os.O_CREAT | os.O_WRONLY | os.O_APPEND,
            0o600,
        )
        try:
            stream = os.fdopen(
                fd,
                self.mode,
                encoding=self.encoding,
                errors=self.errors,
            )
        except BaseException:
            os.close(fd)
            raise
        _chmod_private(path)
        return stream

    def doRollover(self) -> None:
        super().doRollover()
        if os.name != "posix":
            return
        base = self.baseFilename
        _chmod_private(Path(base))
        for index in range(1, self.backupCount + 1):
            backup = Path(f"{base}.{index}")
            if backup.exists():
                _chmod_private(backup)


class _FileLineSink:
    def __init__(
        self,
        path: Path,
        *,
        max_bytes: int,
        backup_count: int,
    ) -> None:
        self._handler = _SecureRotatingFileHandler(
            path,
            max_bytes=max_bytes,
            backup_count=backup_count,
        )
        self._handler.setFormatter(logging.Formatter("%(message)s"))

    def write_line(self, line: str) -> None:
        record = logging.LogRecord(
            name="pda_logging.file",
            level=logging.INFO,
            pathname="",
            lineno=0,
            msg="%s",
            args=(line,),
            exc_info=None,
        )
        self._handler.handle(record)

    def close(self) -> None:
        self._handler.close()


class _StreamLineSink:
    def __init__(self, stream: TextIO | None) -> None:
        self._stream = stream
        self._lock = threading.Lock()

    def write_line(self, line: str) -> None:
        stream = self._stream if self._stream is not None else sys.stderr
        with self._lock:
            stream.write(line + "\n")
            flush = getattr(stream, "flush", None)
            if callable(flush):
                flush()


def _level_from_number(levelno: int) -> LogLevel:
    if levelno >= ERROR_LEVEL_NUM:
        return LogLevel.ERROR
    if levelno >= WARNING_LEVEL_NUM:
        return LogLevel.WARNING
    if levelno >= INFO_LEVEL_NUM:
        return LogLevel.INFO
    if levelno >= DEBUG_LEVEL_NUM:
        return LogLevel.DEBUG
    return LogLevel.TRACE


def _extract_envelope(record: logging.LogRecord) -> EventEnvelope | None:
    candidates = (
        getattr(record, "envelope", None),
        getattr(record, "pda_envelope", None),
        record.msg,
    )
    for candidate in candidates:
        if isinstance(candidate, EventEnvelope):
            return candidate
        if isinstance(candidate, Mapping):
            try:
                return EventEnvelope.from_dict(candidate)
            except (TypeError, ValueError):
                continue
    return None


def _envelope_from_record(record: logging.LogRecord) -> EventEnvelope:
    existing = _extract_envelope(record)
    if existing is not None:
        return existing

    name = record.name if isinstance(record.name, str) and record.name else "logging"
    component = "uvicorn" if name == "uvicorn" or name.startswith("uvicorn.") else name
    event = f"{name}.log"
    try:
        raw_message = record.getMessage()
    except Exception:  # noqa: BLE001 - never fail record conversion
        raw_message = ""
    message = raw_message if isinstance(raw_message, str) else str(raw_message)

    outcome = "ok"
    reason: str | None = None
    exc_info: Any = record.exc_info
    if exc_info and len(exc_info) > 1 and exc_info[1] is not None:
        outcome = "failed"
        try:
            _, reason = classify_exception(exc_info[1])
        except Exception:  # noqa: BLE001 - classification is best effort
            reason = "internal_error"

    return EventEnvelope(
        timestamp=format_utc_timestamp(),
        level=_level_from_number(record.levelno),
        component=component,
        trace=get_trace_dict(),
        event=event,
        message=message,
        outcome=outcome,
        reason=reason,
        duration_ms=None,
        fields={},
    )


class _RootHandler(logging.Handler):
    """Single root handler that fans out to line and envelope sinks."""

    def __init__(
        self,
        formatter: SafeFormatter,
        *,
        line_sinks: Sequence[Any],
        envelope_sinks: Sequence[SafeSink],
    ) -> None:
        super().__init__(level=TRACE_LEVEL_NUM)
        self.setFormatter(formatter)
        self._line_sinks = tuple(line_sinks)
        self._envelope_sinks = tuple(envelope_sinks)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            envelope = _envelope_from_record(record)
            self.dispatch(envelope)
        except Exception:  # noqa: BLE001 - logging must never propagate
            return

    def _format_envelope(self, envelope: EventEnvelope) -> str:
        formatter = self.formatter
        if isinstance(formatter, SafeFormatter):
            return formatter.format_envelope(envelope)
        if formatter is not None:
            return SafeFormatter(formatter).format_envelope(envelope)
        return SafeFormatter(ConsoleFormatter()).format_envelope(envelope)

    def dispatch(self, envelope: EventEnvelope) -> None:
        line = self._format_envelope(envelope)
        for sink in self._line_sinks:
            sink.write_line(line, envelope)
        for sink in self._envelope_sinks:
            sink.write(envelope)


_MANAGED_LOGGERS: set[str] = set()
_GLOBAL_LOCK = threading.RLock()


def _resolve_base_level(config: LoggingRuntimeConfig) -> LogLevel:
    if config.level is not None:
        return normalize_level(config.level, default=LogLevel.INFO)
    return LogLevel.DEBUG if config.debug else LogLevel.INFO


def _apply_logger_levels(config: LoggingRuntimeConfig) -> None:
    desired: dict[str, int] = {}
    for name, level in config.component_levels.items():
        desired[name] = _LEVEL_NUMBERS[normalize_level(level)]
    for name, level in config.third_party_levels.items():
        desired[name] = _LEVEL_NUMBERS[normalize_level(level)]

    aiosqlite_override = _lookup_level_override(
        config.third_party_levels,
        "aiosqlite",
    )
    if aiosqlite_override is None:
        aiosqlite_override = _lookup_level_override(
            config.component_levels,
            "aiosqlite",
        )
    if aiosqlite_override is None:
        desired["aiosqlite"] = _LEVEL_NUMBERS[_DEFAULT_AIOSQLITE_LEVEL]

    for name in _MANAGED_LOGGERS - set(desired) - set(_UVICORN_LOGGERS):
        logging.getLogger(name).setLevel(logging.NOTSET)
    for name, level_num in desired.items():
        logging.getLogger(name).setLevel(level_num)
    _MANAGED_LOGGERS.clear()
    _MANAGED_LOGGERS.update(desired)
    _MANAGED_LOGGERS.update(_UVICORN_LOGGERS)


def _safe_close_handler(handler: Any) -> None:
    try:
        handler.close()
    except Exception:  # noqa: BLE001 - cleanup must not fail setup
        return


def _isolate_uvicorn(config: LoggingRuntimeConfig) -> None:
    for name in _UVICORN_LOGGERS:
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            _safe_close_handler(handler)
        # Clear filters left behind by a previous isolation (for example the
        # API middleware filters) so a fresh runtime configuration starts from
        # clean Uvicorn loggers.
        for item in list(logger.filters):
            logger.removeFilter(item)
        logger.propagate = True
        override = _lookup_level_override(
            config.third_party_levels,
            name,
        )
        if override is None:
            override = _lookup_level_override(
                config.component_levels,
                name,
            )
        if override is not None:
            logger.setLevel(_LEVEL_NUMBERS[override])
        else:
            logger.setLevel(logging.NOTSET)
        if name == _WEBSOCKET_KEEPALIVE_LOGGER:
            install_websocket_keepalive_filter()


def _reset_managed_loggers() -> None:
    for name in _MANAGED_LOGGERS:
        logging.getLogger(name).setLevel(logging.NOTSET)
    for name in _MANAGED_LOGGERS | {_WEBSOCKET_KEEPALIVE_LOGGER}:
        logger = logging.getLogger(name)
        for item in list(logger.filters):
            if isinstance(item, WebSocketKeepaliveFilter):
                logger.removeFilter(item)
    _MANAGED_LOGGERS.clear()
    root = logging.getLogger()
    root.setLevel(logging.WARNING)


class LoggingRuntime:
    """Configured logging runtime returned by :func:`configure_logging`."""

    def __init__(
        self,
        config: LoggingRuntimeConfig | None = None,
        *,
        rng: Callable[[], float] | None = None,
    ) -> None:
        if config is None:
            config = LoggingRuntimeConfig()
        if not isinstance(config, LoggingRuntimeConfig):
            raise TypeError("config must be a LoggingRuntimeConfig or None")
        if rng is not None and not callable(rng):
            raise TypeError("rng must be callable or None")

        self._config = config
        self._rng = rng if rng is not None else config.rng
        self._base_level = _resolve_base_level(config)
        self._closed = False
        self._shutdown_lock = threading.Lock()
        self._dedup_lock = threading.Lock()
        self._dedup_keys: OrderedDict[tuple[Any, ...], None] = OrderedDict()

        layout = ConsoleLayout(
            timezone=config.timezone,
            max_field_length=config.max_field_length,
            max_line_bytes=config.max_line_bytes,
            include_message=True,
        )
        if config.format == "json":
            base_formatter: Any = JsonFormatter(
                layout,
                max_field_length=config.max_field_length,
                max_line_bytes=config.max_line_bytes,
            )
        else:
            base_formatter = ConsoleFormatter(layout)
        self._formatter = SafeFormatter(base_formatter)

        self._safe_sinks: list[SafeSink] = []
        self._async_sinks: list[BoundedAsyncSink] = []
        self._file_line_sinks: list[_FileLineSink] = []

        def console_fallback(line: str) -> None:
            try:
                sink = _StreamLineSink(config.stream)
                sink.write_line(line)
            except Exception:  # noqa: BLE001 - fallback must not raise
                try:
                    sys.stderr.write(line + "\n")
                except Exception:  # noqa: BLE001 - last resort
                    return

        def stderr_fallback(line: str) -> None:
            try:
                sys.stderr.write(line + "\n")
            except Exception:  # noqa: BLE001 - last resort
                return

        console_safe = SafeSink(
            _StreamLineSink(config.stream),
            fallback=stderr_fallback,
        )
        self._safe_sinks.append(console_safe)
        line_sinks: list[Any] = [console_safe]

        if config.file is not None:
            try:
                file_line_sink = _FileLineSink(
                    Path(config.file),
                    max_bytes=config.max_bytes,
                    backup_count=config.backup_count,
                )
            except Exception:  # noqa: BLE001 - keep console logging alive
                file_line_sink = None
            if file_line_sink is not None:
                file_safe = SafeSink(
                    file_line_sink,
                    fallback=console_fallback,
                )
                file_async = BoundedAsyncSink(
                    file_safe,
                    maxsize=config.queue_maxsize,
                    name="pda-logging-file-writer",
                )
                self._safe_sinks.append(file_safe)
                self._async_sinks.append(file_async)
                self._file_line_sinks.append(file_line_sink)
                line_sinks.append(file_async)

        envelope_sinks: list[SafeSink] = []
        for sink in config.extra_sinks:
            safe = sink if isinstance(sink, SafeSink) else SafeSink(
                sink,
                fallback=console_fallback,
            )
            envelope_sinks.append(safe)
            if safe not in self._safe_sinks:
                self._safe_sinks.append(safe)

        self._handler = _RootHandler(
            self._formatter,
            line_sinks=line_sinks,
            envelope_sinks=envelope_sinks,
        )

        self._install_root()
        _apply_logger_levels(config)
        _isolate_uvicorn(config)

    @property
    def config(self) -> LoggingRuntimeConfig:
        return self._config

    @property
    def formatter(self) -> SafeFormatter:
        return self._formatter

    @property
    def handler(self) -> logging.Handler:
        return self._handler

    @property
    def root_handler(self) -> logging.Handler:
        return self._handler

    @property
    def base_level(self) -> LogLevel:
        return self._base_level

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def failure_count(self) -> int:
        total = self._formatter.failure_count
        for sink in self._safe_sinks:
            total += sink.failure_count
        for async_sink in self._async_sinks:
            total += async_sink.failure_count
        return total

    @property
    def dropped_count(self) -> int:
        return sum(sink.dropped_count for sink in self._async_sinks)

    def _install_root(self) -> None:
        root = logging.getLogger()
        for existing in list(root.handlers):
            root.removeHandler(existing)
            _safe_close_handler(existing)
        root.setLevel(_LEVEL_NUMBERS[self._base_level])
        root.addHandler(self._handler)

    def _threshold_for(self, component: str) -> LogLevel:
        override = _lookup_level_override(
            self._config.third_party_levels,
            component,
        )
        if override is None:
            override = _lookup_level_override(
                self._config.component_levels,
                component,
            )
        if override is not None:
            return override
        if component == "aiosqlite" or component.startswith("aiosqlite."):
            return _DEFAULT_AIOSQLITE_LEVEL
        return self._base_level

    def is_enabled(self, component: str, level: LogLevel | str) -> bool:
        """Return whether ``level`` passes the threshold for ``component``."""

        parsed = parse_level(level)
        return _LEVEL_NUMBERS[parsed] >= _LEVEL_NUMBERS[self._threshold_for(component)]

    @staticmethod
    def _resolve_trace(
        trace: Mapping[str, Any] | TraceCarrier | None,
    ) -> dict[str, Any] | None:
        if trace is None:
            return get_trace_dict()
        if isinstance(trace, TraceCarrier):
            return trace.to_dict()
        if isinstance(trace, Mapping):
            return dict(trace)
        raise TypeError("trace must be a mapping, TraceCarrier, or None")

    def _should_sample(
        self,
        component: str,
        event: str,
        level: LogLevel,
        terminal: bool,
    ) -> bool:
        if terminal or level == LogLevel.ERROR:
            return False
        if component == "audit" or component.startswith("audit."):
            return False
        if event == "audit" or event.startswith("audit."):
            return False
        sampling = self._config.sampling
        if sampling == _SAMPLING_OFF:
            return False
        rate = float(sampling)
        if rate >= 1.0:
            return False
        if rate <= 0.0:
            return True
        rng = self._rng if self._rng is not None else random.random
        try:
            value = float(rng())
        except Exception:  # noqa: BLE001 - never fail logging on RNG error
            return False
        if not math.isfinite(value):
            return False
        return value >= rate

    def _build_envelope(
        self,
        *,
        component: str,
        event: str,
        level: LogLevel,
        message: str,
        outcome: str,
        reason: str | None,
        duration_ms: int | None,
        fields: Mapping[str, Any] | None,
        trace: dict[str, Any] | None,
    ) -> EventEnvelope:
        sanitized_fields = sanitize_fields(
            {} if fields is None else fields,
            max_field_length=self._config.max_field_length,
        )
        return EventEnvelope(
            timestamp=format_utc_timestamp(),
            level=level,
            component=component,
            trace=trace,
            event=event,
            message=message,
            outcome=outcome,
            reason=reason,
            duration_ms=duration_ms,
            fields=sanitized_fields,
        )

    def _dedup_key(
        self,
        event: str,
        trace: Mapping[str, Any] | None,
        dedup_key: str | None,
    ) -> tuple[Any, ...] | None:
        if dedup_key is not None:
            return ("explicit", str(dedup_key))
        trace_map = trace or {}

        def value(name: str) -> str | None:
            raw = trace_map.get(name)
            if raw is None:
                return None
            return raw if isinstance(raw, str) else str(raw)

        trace_id = value("trace_id")
        turn_id = value("turn_id")
        job_id = value("job_id")
        tool_call_id = value("tool_call_id")
        if (
            trace_id is None
            and turn_id is None
            and job_id is None
            and tool_call_id is None
        ):
            # No explicit key and no trace identity: do not collapse distinct
            # trace-less calls onto one synthetic key.
            return None
        return (
            "auto",
            event,
            trace_id,
            turn_id,
            job_id,
            tool_call_id,
        )

    def _claim_dedup(self, key: tuple[Any, ...]) -> bool:
        with self._dedup_lock:
            if key in self._dedup_keys:
                return False
            self._dedup_keys[key] = None
            while len(self._dedup_keys) > self._config.dedup_max_size:
                self._dedup_keys.popitem(last=False)
            return True

    def emit(
        self,
        component: str,
        event: str,
        *,
        level: LogLevel | str = LogLevel.INFO,
        message: str = "",
        outcome: str = "ok",
        reason: str | None = None,
        duration_ms: int | None = None,
        fields: Mapping[str, Any] | None = None,
        trace: Mapping[str, Any] | TraceCarrier | None = None,
        terminal: bool = False,
    ) -> bool:
        """Emit one structured event through the configured runtime sinks."""

        if self._closed:
            return False
        parsed_level = parse_level(level)
        if not self.is_enabled(component, parsed_level):
            return False
        resolved_trace = self._resolve_trace(trace)
        if self._should_sample(component, event, parsed_level, terminal):
            return False
        envelope = self._build_envelope(
            component=component,
            event=event,
            level=parsed_level,
            message=message,
            outcome=outcome,
            reason=reason,
            duration_ms=duration_ms,
            fields=fields,
            trace=resolved_trace,
        )
        try:
            self._handler.dispatch(envelope)
        except Exception:  # noqa: BLE001 - logging never propagates
            return False
        return True

    def emit_once(
        self,
        component: str,
        event: str,
        *,
        dedup_key: str | None = None,
        level: LogLevel | str = LogLevel.INFO,
        message: str = "",
        outcome: str = "ok",
        reason: str | None = None,
        duration_ms: int | None = None,
        fields: Mapping[str, Any] | None = None,
        trace: Mapping[str, Any] | TraceCarrier | None = None,
        terminal: bool = False,
    ) -> bool:
        """Emit a terminal/unique event at most once for its dedup key."""

        if self._closed:
            return False
        parsed_level = parse_level(level)
        if not self.is_enabled(component, parsed_level):
            return False
        resolved_trace = self._resolve_trace(trace)
        if self._should_sample(component, event, parsed_level, terminal):
            return False
        envelope = self._build_envelope(
            component=component,
            event=event,
            level=parsed_level,
            message=message,
            outcome=outcome,
            reason=reason,
            duration_ms=duration_ms,
            fields=fields,
            trace=resolved_trace,
        )
        key = self._dedup_key(event, resolved_trace, dedup_key)
        if key is not None and not self._claim_dedup(key):
            return False
        try:
            self._handler.dispatch(envelope)
        except Exception:  # noqa: BLE001 - logging never propagates
            return False
        return True

    def flush(self, timeout: float | None = None) -> bool:
        """Drain asynchronous writers within ``timeout`` seconds."""

        effective = (
            self._config.shutdown_timeout_seconds
            if timeout is None
            else _require_timeout("timeout", timeout)
        )
        deadline = time.monotonic() + effective
        ok = True
        for sink in self._async_sinks:
            remaining = max(0.0, deadline - time.monotonic())
            if not sink.flush(remaining):
                ok = False
        return ok

    def shutdown(self, timeout: float | None = None) -> bool:
        """Drain writers, close file handles and remove the root handler."""

        with self._shutdown_lock:
            if self._closed:
                return True
            self._closed = True
            effective = (
                self._config.shutdown_timeout_seconds
                if timeout is None
                else _require_timeout("timeout", timeout)
            )
            deadline = time.monotonic() + effective
            ok = True
            for sink in self._async_sinks:
                remaining = max(0.0, deadline - time.monotonic())
                if not sink.close(remaining):
                    ok = False
            for file_sink in self._file_line_sinks:
                try:
                    file_sink.close()
                except Exception:  # noqa: BLE001 - cleanup continues
                    ok = False
            root = logging.getLogger()
            root.removeHandler(self._handler)
            _safe_close_handler(self._handler)
            return ok


_RUNTIME: LoggingRuntime | None = None


def _safe_shutdown_runtime(runtime: LoggingRuntime) -> None:
    try:
        runtime.shutdown(runtime.config.shutdown_timeout_seconds)
    except Exception:  # noqa: BLE001 - replace runtime safely
        return


def configure_logging(
    config: LoggingRuntimeConfig | None = None,
    *,
    rng: Callable[[], float] | None = None,
) -> LoggingRuntime:
    """Install a single root handler chain and return the active runtime.

    Any previously configured runtime is shut down first and any existing
    root handlers (for example duplicate ``basicConfig`` handlers) are
    cleared. The installed root handler is always wrapped in
    :class:`SafeFormatter`. ``uvicorn``, ``uvicorn.error`` and
    ``uvicorn.access`` are isolated to propagate through the same root chain.
    """

    global _RUNTIME
    cfg = config if config is not None else LoggingRuntimeConfig()
    if not isinstance(cfg, LoggingRuntimeConfig):
        raise TypeError("config must be a LoggingRuntimeConfig or None")
    with _GLOBAL_LOCK:
        previous = _RUNTIME
        if previous is not None:
            _safe_shutdown_runtime(previous)
            _RUNTIME = None
        runtime = LoggingRuntime(cfg, rng=rng)
        _RUNTIME = runtime
        return runtime


def shutdown_logging(timeout: float | None = None) -> bool:
    """Flush and stop the active runtime within a bounded timeout.

    Returns ``True`` when the async writers drained and the runtime stopped
    within the timeout, ``False`` otherwise. File handles are closed and the
    installed root handler is removed. Calling it without an active runtime
    is a no-op that returns ``True``.
    """

    global _RUNTIME
    with _GLOBAL_LOCK:
        runtime = _RUNTIME
        _RUNTIME = None
        if runtime is None:
            _reset_managed_loggers()
            return True
        result = runtime.shutdown(timeout)
        _reset_managed_loggers()
        return result


def emit(
    component: str,
    event: str,
    *,
    level: LogLevel | str = LogLevel.INFO,
    message: str = "",
    outcome: str = "ok",
    reason: str | None = None,
    duration_ms: int | None = None,
    fields: Mapping[str, Any] | None = None,
    trace: Mapping[str, Any] | TraceCarrier | None = None,
    terminal: bool = False,
) -> bool:
    """Emit one structured event through the active runtime.

    Returns ``False`` when no runtime is configured, the event is below the
    component threshold, or sampling suppresses it.
    """

    runtime = _RUNTIME
    if runtime is None:
        return False
    return runtime.emit(
        component,
        event,
        level=level,
        message=message,
        outcome=outcome,
        reason=reason,
        duration_ms=duration_ms,
        fields=fields,
        trace=trace,
        terminal=terminal,
    )


def emit_once(
    component: str,
    event: str,
    *,
    dedup_key: str | None = None,
    level: LogLevel | str = LogLevel.INFO,
    message: str = "",
    outcome: str = "ok",
    reason: str | None = None,
    duration_ms: int | None = None,
    fields: Mapping[str, Any] | None = None,
    trace: Mapping[str, Any] | TraceCarrier | None = None,
    terminal: bool = False,
) -> bool:
    """Emit a terminal/unique event exactly once for its dedup key."""

    runtime = _RUNTIME
    if runtime is None:
        return False
    return runtime.emit_once(
        component,
        event,
        dedup_key=dedup_key,
        level=level,
        message=message,
        outcome=outcome,
        reason=reason,
        duration_ms=duration_ms,
        fields=fields,
        trace=trace,
        terminal=terminal,
    )


@dataclass(frozen=True, slots=True)
class ComponentLogger:
    """Per-component facade over :func:`emit` and :func:`emit_once`.

    Level methods (``trace``/``debug``/``info``/``warning``/``error``) accept
    a human message. If the message is a single dotted token such as
    ``"chat.turn.started"`` it is treated as the stable event name and the
    message is left empty; otherwise the event defaults to
    ``f"{component}.log"`` and the message is carried in the envelope. They
    never attach separate stream handlers, so output is never duplicated.
    """

    component: str

    def __post_init__(self) -> None:
        if not isinstance(self.component, str) or not self.component.strip():
            raise ValueError("component must be a non-empty string")

    def _log(
        self,
        level: LogLevel,
        message: str = "",
        *,
        event: str | None = None,
        **kwargs: Any,
    ) -> bool:
        if event is not None:
            event_name = event
            envelope_message = message
        elif (
            isinstance(message, str)
            and "." in message
            and not any(character.isspace() for character in message)
        ):
            event_name = message
            envelope_message = ""
        else:
            event_name = f"{self.component}.log"
            envelope_message = message
        return emit(
            self.component,
            event_name,
            level=level,
            message=envelope_message,
            **kwargs,
        )

    def trace(self, message: str = "", *, event: str | None = None, **kwargs: Any) -> bool:
        return self._log(LogLevel.TRACE, message, event=event, **kwargs)

    def debug(self, message: str = "", *, event: str | None = None, **kwargs: Any) -> bool:
        return self._log(LogLevel.DEBUG, message, event=event, **kwargs)

    def info(self, message: str = "", *, event: str | None = None, **kwargs: Any) -> bool:
        return self._log(LogLevel.INFO, message, event=event, **kwargs)

    def warning(self, message: str = "", *, event: str | None = None, **kwargs: Any) -> bool:
        return self._log(LogLevel.WARNING, message, event=event, **kwargs)

    def error(self, message: str = "", *, event: str | None = None, **kwargs: Any) -> bool:
        return self._log(LogLevel.ERROR, message, event=event, **kwargs)

    def emit(
        self,
        event: str,
        *,
        level: LogLevel | str = LogLevel.INFO,
        message: str = "",
        outcome: str = "ok",
        reason: str | None = None,
        duration_ms: int | None = None,
        fields: Mapping[str, Any] | None = None,
        trace: Mapping[str, Any] | TraceCarrier | None = None,
        terminal: bool = False,
    ) -> bool:
        return emit(
            self.component,
            event,
            level=level,
            message=message,
            outcome=outcome,
            reason=reason,
            duration_ms=duration_ms,
            fields=fields,
            trace=trace,
            terminal=terminal,
        )

    def emit_once(
        self,
        event: str,
        *,
        dedup_key: str | None = None,
        level: LogLevel | str = LogLevel.INFO,
        message: str = "",
        outcome: str = "ok",
        reason: str | None = None,
        duration_ms: int | None = None,
        fields: Mapping[str, Any] | None = None,
        trace: Mapping[str, Any] | TraceCarrier | None = None,
        terminal: bool = False,
    ) -> bool:
        return emit_once(
            self.component,
            event,
            dedup_key=dedup_key,
            level=level,
            message=message,
            outcome=outcome,
            reason=reason,
            duration_ms=duration_ms,
            fields=fields,
            trace=trace,
            terminal=terminal,
        )


def get_logger(component: str) -> ComponentLogger:
    """Return a :class:`ComponentLogger` facade for ``component``."""

    return ComponentLogger(component)
