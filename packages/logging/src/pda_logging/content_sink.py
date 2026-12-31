"""Isolated content-capture file sink for PDA logging (LOG-09).

This module is standard-library only and depends only on the logging core
(``pda_logging.content``). It owns the physical storage for raw content
capture records, which are kept strictly separate from operational log files,
console output, JSON operational output and audit records:

* Records are written as JSON Lines to a dedicated content file.
* On POSIX the active file and every rotated backup are created atomically
  with ``0600`` and newly created parent directories use ``0700``. On Windows
  the file inherits the NTFS ACL of its parent directory.
* Size-based rotation reuses ``max_bytes`` (default ``10_485_760``) and
  ``backup_count`` (default ``5``) and keeps ``0600`` on rotated files.
* ``retention_days`` optionally deletes rotated content backup files older
  than the configured number of days. When it is ``None`` size rotation only
  applies and no age-based deletion happens. Retention only considers rotated
  content backups (``<content file>.<digits>``); operational log files are
  never touched.
* Writes go through a bounded asynchronous writer queue. ``write_content`` is
  non-blocking and uses ``put_nowait``. A full queue increments the
  thread-safe ``dropped_count``; a serialization or write error increments
  ``failure_count``. Failures never fall back to writing raw content to
  operational logs.
* ``flush(timeout=...)`` and ``close(timeout=...)`` drain queued records within
  a bounded timeout.
* :func:`open_content_file_sink` never raises when the target path cannot be
  opened or created: it returns a disabled sink (``enabled`` is ``False``) and
  emits a safe ``logging_content_sink_unavailable`` operational warning that
  carries only the safe reason code and ``filename=path.name`` (never an
  absolute path or raw exception text). Callers can continue booting without
  content capture.
"""

from __future__ import annotations

import json
import logging
import math
import os
import queue
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, TextIO

from pda_logging.content import CONTENT_SINK_UNAVAILABLE_REASON

__all__ = [
    "CONTENT_SINK_UNAVAILABLE_EVENT",
    "DEFAULT_BACKUP_COUNT",
    "DEFAULT_MAX_BYTES",
    "DEFAULT_QUEUE_MAXSIZE",
    "ContentFileSink",
    "open_content_file_sink",
]

CONTENT_SINK_UNAVAILABLE_EVENT = "logging_content_sink_unavailable"
DEFAULT_MAX_BYTES = 10_485_760
DEFAULT_BACKUP_COUNT = 5
DEFAULT_QUEUE_MAXSIZE = 1024

_SENTINEL = object()
_SECONDS_PER_DAY = 86_400.0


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


def _unlink_quiet(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        return
    except OSError:
        return


def _emit_unavailable(
    path: Path,
    *,
    operational_emit: Callable[..., Any] | None,
) -> None:
    reason = CONTENT_SINK_UNAVAILABLE_REASON
    fields: dict[str, Any] = {
        "reason": reason,
        "filename": path.name,
    }
    if operational_emit is not None:
        try:
            operational_emit(
                "logging",
                CONTENT_SINK_UNAVAILABLE_EVENT,
                level="warning",
                outcome="failed",
                reason=reason,
                fields=fields,
            )
            return
        except Exception:  # noqa: BLE001 - warning must never propagate
            return
    try:
        logging.getLogger("pda_logging.content_sink").warning(
            "%s reason=%s filename=%s",
            CONTENT_SINK_UNAVAILABLE_EVENT,
            reason,
            path.name,
        )
    except Exception:  # noqa: BLE001 - logging must never propagate
        return


class ContentFileSink:
    """Bounded, isolated JSON Lines content sink with secure rotation.

    The sink writes each record as one JSON object per line to ``path``. It
    never writes to operational log files, the console or JSON operational
    output. ``write_content`` only enqueues; a single daemon worker thread
    performs serialization and file writes, rotation and retention pruning.

    Create an instance directly when open failures should raise, or use
    :func:`open_content_file_sink` for boot-safe construction that disables
    the sink instead of raising.
    """

    def __init__(
        self,
        path: str | Path,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        backup_count: int = DEFAULT_BACKUP_COUNT,
        retention_days: int | None = None,
        queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE,
        now_fn: Callable[[], float] = time.time,
        name: str = "pda-logging-content-writer",
        operational_emit: Callable[..., Any] | None = None,
    ) -> None:
        if not isinstance(path, (str, Path)):
            raise TypeError("path must be a string or Path")
        self._path = Path(path)
        self._max_bytes = _require_int("max_bytes", max_bytes, minimum=1)
        self._backup_count = _require_int(
            "backup_count",
            backup_count,
            minimum=0,
        )
        if retention_days is None:
            self._retention_days: int | None = None
        else:
            self._retention_days = _require_int(
                "retention_days",
                retention_days,
                minimum=0,
            )
        self._queue_maxsize = _require_int(
            "queue_maxsize",
            queue_maxsize,
            minimum=1,
        )
        if not callable(now_fn):
            raise TypeError("now_fn must be callable")
        if operational_emit is not None and not callable(operational_emit):
            raise TypeError("operational_emit must be callable or None")
        self._now_fn = now_fn
        self._operational_emit = operational_emit

        self._queue: queue.Queue[object] = queue.Queue(maxsize=self._queue_maxsize)
        self._state_lock = threading.Lock()
        self._count_lock = threading.Lock()
        self._io_lock = threading.Lock()
        self._pending_cond = threading.Condition()
        self._pending = 0
        self._dropped_count = 0
        self._failure_count = 0
        self._closed = False
        self._stream: TextIO | None = None
        self._current_size = 0
        self._enabled = False
        self._thread: threading.Thread | None = None

        self._open_stream()
        with self._io_lock:
            self._prune_expired_backups_locked()
        self._enabled = True
        self._thread = threading.Thread(
            target=self._run,
            name=name,
            daemon=True,
        )
        self._thread.start()

    @classmethod
    def disabled(
        cls,
        path: str | Path,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        backup_count: int = DEFAULT_BACKUP_COUNT,
        retention_days: int | None = None,
        queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE,
        now_fn: Callable[[], float] = time.time,
        operational_emit: Callable[..., Any] | None = None,
    ) -> ContentFileSink:
        """Return a disabled sink that performs no file I/O."""

        sink = cls.__new__(cls)
        sink._path = Path(path)
        sink._max_bytes = max_bytes
        sink._backup_count = backup_count
        sink._retention_days = retention_days
        sink._queue_maxsize = queue_maxsize
        sink._now_fn = now_fn
        sink._operational_emit = operational_emit
        sink._queue = queue.Queue(maxsize=queue_maxsize)
        sink._state_lock = threading.Lock()
        sink._count_lock = threading.Lock()
        sink._io_lock = threading.Lock()
        sink._pending_cond = threading.Condition()
        sink._pending = 0
        sink._dropped_count = 0
        sink._failure_count = 0
        sink._closed = True
        sink._stream = None
        sink._current_size = 0
        sink._enabled = False
        sink._thread = None
        return sink

    @property
    def path(self) -> Path:
        return self._path

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    @property
    def backup_count(self) -> int:
        return self._backup_count

    @property
    def retention_days(self) -> int | None:
        return self._retention_days

    @property
    def maxsize(self) -> int:
        return self._queue_maxsize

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
            self._dropped_count += 1

    def _now(self) -> float:
        try:
            return float(self._now_fn())
        except Exception:  # noqa: BLE001 - clock failure must not raise
            return time.time()

    def _open_stream(self) -> None:
        with self._io_lock:
            self._open_stream_locked()

    def _open_stream_locked(self) -> None:
        path = self._path
        _ensure_private_parent(path.parent)
        if os.name == "posix":
            # Create the file atomically with 0600 so a new content file is
            # never briefly readable by other users before a separate chmod.
            fd = os.open(
                path,
                os.O_CREAT | os.O_WRONLY | os.O_APPEND,
                0o600,
            )
            try:
                stream = os.fdopen(
                    fd,
                    "a",
                    encoding="utf-8",
                    newline="\n",
                )
            except BaseException:
                os.close(fd)
                raise
            _chmod_private(path)
            size = os.fstat(stream.fileno()).st_size
        else:
            stream = path.open("a", encoding="utf-8", newline="\n")
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
        self._stream = stream
        self._current_size = size

    def _close_stream(self) -> None:
        with self._io_lock:
            self._close_stream_locked()

    def _close_stream_locked(self) -> None:
        stream = self._stream
        self._stream = None
        if stream is None:
            return
        try:
            stream.close()
        except Exception:  # noqa: BLE001 - cleanup must not raise
            return

    def _rotate_locked(self) -> None:
        self._close_stream_locked()
        base = self._path
        now = self._now()
        if self._backup_count > 0:
            oldest = Path(f"{base}.{self._backup_count}")
            _unlink_quiet(oldest)
            for index in range(self._backup_count - 1, 0, -1):
                source = Path(f"{base}.{index}")
                destination = Path(f"{base}.{index + 1}")
                if source.exists():
                    _unlink_quiet(destination)
                    os.replace(source, destination)
                    _chmod_private(destination)
            if base.exists():
                first = Path(f"{base}.1")
                _unlink_quiet(first)
                os.replace(base, first)
                _chmod_private(first)
                try:
                    os.utime(first, (now, now))
                except OSError:
                    pass
        else:
            _unlink_quiet(base)
        self._open_stream_locked()
        self._prune_expired_backups_locked(now=now)

    def _rotate(self) -> None:
        with self._io_lock:
            self._rotate_locked()

    def _prune_expired_backups_locked(
        self,
        *,
        now: float | None = None,
    ) -> int:
        if self._retention_days is None:
            return 0
        current_time = self._now() if now is None else now
        cutoff_seconds = self._retention_days * _SECONDS_PER_DAY
        directory = self._path.parent
        base_name = self._path.name
        prefix = f"{base_name}."
        removed = 0
        try:
            entries = list(directory.iterdir())
        except OSError:
            return 0
        for entry in entries:
            name = entry.name
            if not name.startswith(prefix):
                continue
            suffix = name[len(prefix) :]
            if not suffix.isdigit():
                continue
            if entry == self._path:
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                continue
            if current_time - mtime > cutoff_seconds:
                try:
                    entry.unlink()
                except OSError:
                    continue
                removed += 1
        return removed

    def prune_expired_backups(self) -> int:
        """Delete rotated content backups older than ``retention_days``.

        Returns the number of deleted backup files. When ``retention_days``
        is ``None`` nothing is deleted. Only files named
        ``<content file>.<digits>`` in the content file's directory are
        considered, so operational log files are never touched.
        """

        if not self._enabled or self._retention_days is None:
            return 0
        with self._io_lock:
            return self._prune_expired_backups_locked()

    def _write_line(self, line: str) -> None:
        with self._io_lock:
            stream = self._stream
            if stream is None:
                raise OSError("content sink stream is closed")
            encoded_length = len(line.encode("utf-8")) + 1
            if (
                self._current_size > 0
                and self._current_size + encoded_length > self._max_bytes
            ):
                self._rotate_locked()
                stream = self._stream
                if stream is None:
                    raise OSError("content sink stream is closed")
            stream.write(line + "\n")
            stream.flush()
            self._current_size += encoded_length

    def _run(self) -> None:
        try:
            while True:
                try:
                    item = self._queue.get(timeout=0.05)
                except queue.Empty:
                    if self.closed and self.pending == 0:
                        break
                    continue
                if item is _SENTINEL:
                    self._queue.task_done()
                    break
                try:
                    if isinstance(item, str):
                        self._write_line(item)
                except Exception:  # noqa: BLE001 - isolate worker failures
                    self._record_failure()
                finally:
                    self._queue.task_done()
                    with self._pending_cond:
                        self._pending -= 1
                        self._pending_cond.notify_all()
        finally:
            self._close_stream()

    def write_content(self, record: Mapping[str, Any]) -> None:
        """Enqueue one content record without blocking the caller."""

        if not self._enabled:
            return
        try:
            line = json.dumps(
                record,
                ensure_ascii=False,
                separators=(",", ":"),
                default=str,
            )
        except Exception:  # noqa: BLE001 - serialization must not raise
            self._record_failure()
            return
        with self._state_lock:
            if self._closed:
                self._record_drop()
                return
            with self._pending_cond:
                self._pending += 1
            try:
                self._queue.put_nowait(line)
            except queue.Full:
                with self._pending_cond:
                    self._pending -= 1
                    self._pending_cond.notify_all()
                self._record_drop()
                return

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
        """Wait for queued content records to drain within ``timeout``."""

        if not self._enabled:
            return True
        bounded = None if timeout is None else _require_timeout("timeout", timeout)
        deadline = (
            None if bounded is None else time.monotonic() + bounded
        )
        return self._wait_pending(deadline)

    def close(self, timeout: float | None = None) -> bool:
        """Drain queued records and stop the worker within ``timeout``."""

        if not self._enabled:
            with self._state_lock:
                self._closed = True
            return True
        bounded = None if timeout is None else _require_timeout("timeout", timeout)
        deadline = (
            None if bounded is None else time.monotonic() + bounded
        )
        with self._state_lock:
            self._closed = True
        drained = self._wait_pending(deadline)
        if drained:
            try:
                self._queue.put_nowait(_SENTINEL)
            except queue.Full:
                pass
        thread = self._thread
        if thread is not None and thread.is_alive():
            remaining = (
                None
                if deadline is None
                else max(0.0, deadline - time.monotonic())
            )
            thread.join(remaining)
        if thread is None or not thread.is_alive():
            self._close_stream()
            return drained
        return False


def open_content_file_sink(
    path: str | Path,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    backup_count: int = DEFAULT_BACKUP_COUNT,
    retention_days: int | None = None,
    queue_maxsize: int = DEFAULT_QUEUE_MAXSIZE,
    now_fn: Callable[[], float] = time.time,
    name: str = "pda-logging-content-writer",
    operational_emit: Callable[..., Any] | None = None,
) -> ContentFileSink:
    """Open a content file sink, disabling it safely on open failure.

    If the target path cannot be created or opened, content capture is
    disabled and a safe ``logging_content_sink_unavailable`` warning is
    emitted with only the reason code and ``filename=path.name``. The
    absolute path and any raw exception text are never emitted, and this
    function does not raise so callers can continue booting.
    """

    target: Path | None = (
        Path(path) if isinstance(path, (str, Path)) else None
    )
    try:
        return ContentFileSink(
            path,
            max_bytes=max_bytes,
            backup_count=backup_count,
            retention_days=retention_days,
            queue_maxsize=queue_maxsize,
            now_fn=now_fn,
            name=name,
            operational_emit=operational_emit,
        )
    except OSError:
        if target is not None:
            _emit_unavailable(target, operational_emit=operational_emit)
        return ContentFileSink.disabled(
            path,
            max_bytes=max_bytes,
            backup_count=backup_count,
            retention_days=retention_days,
            queue_maxsize=queue_maxsize,
            now_fn=now_fn,
            operational_emit=operational_emit,
        )
