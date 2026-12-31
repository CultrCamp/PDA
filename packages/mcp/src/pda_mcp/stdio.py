"""Persistent STDIO MCP transport (MCP 2026-07-28, ADR-044, FR-11).

The child process is executed directly (never through a shell) with a minimal
environment and an isolated temporary home. Messages are newline-delimited
JSON-RPC 2.0 on stdin/stdout; stderr is drained and discarded.
"""

from __future__ import annotations

import asyncio
import atexit
import json
import os
import shutil
import signal
import subprocess
import tempfile
import threading
from collections.abc import Callable, Collection, Mapping
from concurrent.futures import Future, InvalidStateError
from pathlib import Path
from typing import Any, Literal, Self, cast
from uuid import UUID

from pda_mcp.model import Integration, IntegrationKind
from pda_mcp.protocol import (
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_VERSION,
    LEGACY_PROTOCOL_VERSIONS,
    MAX_MCP_RESPONSE_BYTES,
    MAX_PROMPTS_COUNT,
    MAX_PROMPTS_LIST_PAGES,
    MAX_RESOURCE_TEMPLATES_COUNT,
    MAX_RESOURCES_COUNT,
    MAX_STDIO_REQUEST_BYTES,
    MAX_TOOLS_COUNT,
    MAX_TOOLS_LIST_PAGES,
    MCP_HEADER_MISMATCH,
    MCP_MISSING_REQUIRED_CLIENT_CAPABILITY,
    MCP_UNSUPPORTED_PROTOCOL_VERSION,
    PROTOCOL_VERSION_LATEST,
    PROTOCOL_VERSION_LEGACY,
    JsonRpcFailure,
    JsonRpcResponse,
    MCPPromptResult,
    MCPResourceResult,
    MCPToolCallOutcome,
    ResponseCache,
    TransportTimeout,
    TransportUnavailable,
    jsonrpc_error_code_to_transport_code,
    latest_meta,
    legacy_initialize_params,
    notification_envelope,
    parse_call_tool_result,
    parse_get_prompt_result,
    parse_jsonrpc_response,
    parse_read_resource_result,
    request_envelope,
    strict_json_loads,
    validate_result_type,
)

_STDIO_CHUNK_SIZE = 65536
_MIN_LINE_LIMIT = 65536
_CANCEL_GRACE_SECONDS = 0.2
_CLOSE_GRACE_SECONDS = 2.0
_LEGACY_METHOD_NOT_FOUND = -32000
_WIDGET_UNSUPPORTED_CODES = frozenset(
    {JSONRPC_METHOD_NOT_FOUND, _LEGACY_METHOD_NOT_FOUND}
)

type _ProcessKey = tuple[UUID, str, tuple[str, ...], str]


class _InvalidDiscoverResult(Exception):
    """Internal marker for a malformed ``server/discover`` result."""


_STDIO_PROCESSES: dict[_ProcessKey, _StdioProcess] = {}
_REGISTRY_LOCK = threading.Lock()
_RESPONSE_CACHES: dict[str, ResponseCache] = {}
_CACHE_LOCK = threading.Lock()


def _lexically_within(path: str, root: str) -> bool:
    normalized_path = os.path.normcase(os.path.normpath(path))
    normalized_root = os.path.normcase(os.path.normpath(root))
    if normalized_path == normalized_root:
        return True
    if not normalized_root.endswith(os.sep):
        normalized_root += os.sep
    return normalized_path.startswith(normalized_root)


def _cwd_path(cwd: str) -> Path:
    if not cwd or "\x00" in cwd:
        raise ValueError("cwd_not_allowed")
    return Path(cwd)


def _require_allowlisted(
    cwd_allowlist: Collection[str],
    is_within: Callable[[str], bool],
) -> None:
    if cwd_allowlist and not any(is_within(root) for root in cwd_allowlist):
        raise ValueError("cwd_not_allowed")


def validate_cwd_registration(
    cwd: str, allowed_cwds: Collection[str]
) -> str:
    """Validate a STDIO working directory when an integration is configured.

    Enforces allowlist root containment lexically so configured
    platform-agnostic paths (for example ``/srv/mcp`` on Windows) remain
    registrable; call-time still requires the directory to exist.
    """
    path = _cwd_path(cwd)
    if not path.is_absolute() and not cwd.startswith(("/", "\\")):
        raise ValueError("cwd_not_allowed")
    _require_allowlisted(
        allowed_cwds, lambda root: _lexically_within(cwd, root)
    )
    return cwd


def validate_cwd_runtime(cwd: str, allowed_cwds: Collection[str]) -> str:
    """Validate a STDIO working directory at call time.

    The directory must exist, resolve without symlinks, and be an absolute real
    directory inside an allowlisted root.
    """
    path = _cwd_path(cwd)
    if not path.is_absolute():
        raise ValueError("cwd_not_allowed")
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise ValueError("cwd_not_allowed") from exc
    if not resolved.is_dir():
        raise ValueError("cwd_not_allowed")
    absolute = Path(os.path.abspath(cwd))
    if os.path.normcase(str(resolved)) != os.path.normcase(str(absolute)):
        raise ValueError("cwd_not_allowed")

    def resolved_within(root: str) -> bool:
        try:
            allowed = Path(root).resolve(strict=True)
        except OSError:
            return False
        return resolved.is_relative_to(allowed)

    _require_allowlisted(allowed_cwds, resolved_within)
    return cwd


def _create_isolated_home() -> str:
    home = tempfile.mkdtemp(prefix="pda-mcp-home-")
    if os.name != "nt":
        os.chmod(home, 0o700)
    return home


def _environment(isolated_home: str) -> dict[str, str]:
    # Minimal, non-secret environment: no inherited credentials or HOME.
    allowed = ("PATH", "SYSTEMROOT", "WINDIR", "LANG", "LC_ALL")
    env = {key: os.environ[key] for key in allowed if key in os.environ}
    env.update(
        {
            "HOME": isolated_home,
            "USERPROFILE": isolated_home,
            "XDG_CONFIG_HOME": isolated_home,
            "XDG_CACHE_HOME": isolated_home,
            "XDG_DATA_HOME": isolated_home,
            "TMPDIR": isolated_home,
            "TEMP": isolated_home,
            "TMP": isolated_home,
        }
    )
    return env


def _spawn_stdio_process(
    command: str,
    args: list[str],
    *,
    cwd: str | None,
    env: dict[str, str],
) -> subprocess.Popen[bytes]:
    if os.name != "nt":
        return subprocess.Popen(
            [command, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            cwd=cwd,
            env=env,
            start_new_session=True,
        )
    return subprocess.Popen(
        [command, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        cwd=cwd,
        env=env,
    )


def _process_poll(process: subprocess.Popen[bytes]) -> int | None:
    poll = getattr(process, "poll", None)
    if callable(poll):
        try:
            result = poll()
        except OSError:
            return -1
        return result if isinstance(result, int) else None
    returncode = getattr(process, "returncode", None)
    return returncode if isinstance(returncode, int) else None


def _kill_process(process: subprocess.Popen[bytes]) -> None:
    if os.name != "nt":
        pid = getattr(process, "pid", None)
        if isinstance(pid, int):
            try:
                os.killpg(pid, signal.SIGKILL)
                return
            except (ProcessLookupError, PermissionError, OSError):
                pass
    try:
        process.kill()
    except OSError:
        pass


def _evict_process(process: _StdioProcess) -> None:
    with _REGISTRY_LOCK:
        if _STDIO_PROCESSES.get(process.key) is process:
            del _STDIO_PROCESSES[process.key]


class _StdioProcess:
    """One persistent child process with newline-delimited JSON-RPC framing."""

    def __init__(
        self,
        *,
        key: _ProcessKey,
        process: subprocess.Popen[bytes],
        home: str,
        max_response_bytes: int,
    ) -> None:
        self.key = key
        self.process = process
        self.home = home
        self.max_response_bytes = max_response_bytes
        self.line_limit = max(max_response_bytes, _MIN_LINE_LIMIT)
        self.era: Literal["latest", "legacy"] | None = None
        self.version = ""
        self._next_id = 0
        self._id_lock = threading.Lock()
        self._stdin_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int, Future[JsonRpcResponse]] = {}
        self._shutdown_lock = threading.Lock()
        self._shutdown_done = False
        self._closed = threading.Event()
        self._reader = threading.Thread(
            target=self._reader_loop,
            name="pda-mcp-stdio-reader",
            daemon=True,
        )
        self._stderr = threading.Thread(
            target=self._stderr_loop,
            name="pda-mcp-stdio-stderr",
            daemon=True,
        )
        self._reader.start()
        self._stderr.start()

    @property
    def alive(self) -> bool:
        if self._closed.is_set():
            return False
        return _process_poll(self.process) is None

    def invalidate_era(self) -> None:
        self.era = None
        self.version = ""

    def _next_request_id(self) -> int:
        with self._id_lock:
            self._next_id += 1
            return self._next_id

    def _write_envelope(self, envelope: Mapping[str, object]) -> None:
        try:
            encoded = json.dumps(
                envelope,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise TransportUnavailable("invalid_arguments") from exc
        if "\n" in encoded or "\r" in encoded:
            raise TransportUnavailable("request_invalid")
        data = encoded.encode("utf-8")
        if len(data) > MAX_STDIO_REQUEST_BYTES:
            raise TransportUnavailable("request_too_large")
        payload = data + b"\n"
        with self._stdin_lock:
            stream = self.process.stdin
            if self._closed.is_set() or stream is None:
                raise TransportUnavailable("transport_unavailable")
            try:
                view = memoryview(payload)
                while view:
                    written = stream.write(view)
                    if written is None or written <= 0:
                        raise OSError("write_failed")
                    view = view[written:]
                stream.flush()
            except (
                BrokenPipeError,
                ConnectionResetError,
                OSError,
                ValueError,
            ) as exc:
                raise TransportUnavailable("transport_unavailable") from exc

    def send_notification(
        self,
        method: str,
        params: Mapping[str, object] | None = None,
    ) -> None:
        self._write_envelope(notification_envelope(method, params))

    def _send_cancel_best_effort(self, request_id: int, reason: str) -> None:
        try:
            self.send_notification(
                "notifications/cancelled",
                {"requestId": request_id, "reason": reason},
            )
        except TransportUnavailable:
            pass

    async def _cancel_and_shutdown(self, request_id: int, reason: str) -> None:
        await asyncio.to_thread(
            self._send_cancel_best_effort, request_id, reason
        )
        await asyncio.to_thread(
            self.shutdown_sync, grace=_CANCEL_GRACE_SECONDS
        )

    def _discard_pending(
        self, request_id: int, future: Future[JsonRpcResponse]
    ) -> None:
        with self._pending_lock:
            if self._pending.get(request_id) is future:
                del self._pending[request_id]
        if not future.done():
            future.cancel()

    def _fail_pending(self, exc: TransportUnavailable) -> None:
        with self._pending_lock:
            pending = list(self._pending.values())
            self._pending.clear()
        for future in pending:
            if future.done():
                continue
            try:
                future.set_exception(exc)
            except InvalidStateError:
                continue

    def _fatal(self, exc: TransportUnavailable) -> None:
        # Clean up the process, pipes and isolated home before resolving
        # pending futures so callers observe a fully shut down transport.
        self.shutdown_sync(grace=0.0, pending_error=exc)

    def _dispatch_line(self, line: bytes) -> None:
        try:
            raw = strict_json_loads(line)
        except ValueError:
            self._fatal(TransportUnavailable("transport_invalid_response"))
            return
        if not isinstance(raw, dict) or raw.get("jsonrpc") != JSONRPC_VERSION:
            self._fatal(TransportUnavailable("transport_invalid_response"))
            return
        if "method" in raw:
            # Notification (no id) or server-to-client request: ignore.
            return
        if "id" not in raw:
            self._fatal(TransportUnavailable("transport_invalid_response"))
            return
        response_id = raw["id"]
        if isinstance(response_id, bool) or not isinstance(
            response_id, (int, str)
        ):
            self._fatal(TransportUnavailable("transport_invalid_response"))
            return
        with self._pending_lock:
            future = self._pending.pop(response_id, None)
        if future is None:
            return
        try:
            response = parse_jsonrpc_response(raw, response_id)
        except TransportUnavailable as exc:
            if not future.done():
                try:
                    future.set_exception(exc)
                except InvalidStateError:
                    pass
            self._fatal(exc)
            return
        if not future.done():
            try:
                future.set_result(response)
            except InvalidStateError:
                pass

    def _reader_loop(self) -> None:
        stream = self.process.stdout
        if stream is None:
            self._fatal(TransportUnavailable("transport_unavailable"))
            return
        buffer = bytearray()
        try:
            while not self._closed.is_set():
                chunk = stream.read(_STDIO_CHUNK_SIZE)
                if not chunk:
                    self._fatal(TransportUnavailable("transport_unavailable"))
                    return
                buffer.extend(chunk)
                while True:
                    newline = buffer.find(b"\n")
                    if newline == -1:
                        if len(buffer) > self.line_limit:
                            self._fatal(
                                TransportUnavailable("response_too_large")
                            )
                            return
                        break
                    line = bytes(buffer[:newline])
                    del buffer[: newline + 1]
                    if (
                        len(line) > self.max_response_bytes
                        or len(line) > self.line_limit
                    ):
                        self._fatal(TransportUnavailable("response_too_large"))
                        return
                    self._dispatch_line(line)
                    if self._closed.is_set():
                        return
        except (OSError, ValueError):
            if not self._closed.is_set():
                self._fatal(TransportUnavailable("transport_unavailable"))

    def _stderr_loop(self) -> None:
        stream = getattr(self.process, "stderr", None)
        if stream is None:
            return
        try:
            while not self._closed.is_set():
                chunk = stream.read(_STDIO_CHUNK_SIZE)
                if not chunk:
                    return
        except (OSError, ValueError):
            return

    def shutdown_sync(
        self,
        *,
        grace: float = 0.0,
        pending_error: TransportUnavailable | None = None,
    ) -> None:
        with self._shutdown_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
            self._closed.set()
            _evict_process(self)
            stdin_stream = getattr(self.process, "stdin", None)
            if stdin_stream is not None:
                try:
                    stdin_stream.close()
                except (OSError, ValueError):
                    pass
            if grace > 0 and _process_poll(self.process) is None:
                try:
                    self.process.wait(timeout=grace)
                except (OSError, subprocess.TimeoutExpired):
                    pass
            if _process_poll(self.process) is None:
                _kill_process(self.process)
            try:
                self.process.wait(timeout=2.0)
            except (OSError, subprocess.TimeoutExpired):
                pass
            for pipe in (
                getattr(self.process, "stdout", None),
                getattr(self.process, "stderr", None),
            ):
                close = getattr(pipe, "close", None)
                if callable(close):
                    try:
                        close()
                    except (OSError, ValueError):
                        pass
            shutil.rmtree(self.home, ignore_errors=True)
            self._fail_pending(
                pending_error
                if pending_error is not None
                else TransportUnavailable("transport_unavailable")
            )

    async def request(
        self,
        method: str,
        params: Mapping[str, object] | None,
        *,
        timeout: float,
    ) -> JsonRpcResponse:
        if self._closed.is_set():
            raise TransportUnavailable("transport_unavailable")
        request_id = self._next_request_id()
        future: Future[JsonRpcResponse] = Future()
        with self._pending_lock:
            if self._closed.is_set():
                raise TransportUnavailable("transport_unavailable")
            self._pending[request_id] = future
        try:
            await asyncio.to_thread(
                self._write_envelope,
                request_envelope(request_id, method, params),
            )
        except asyncio.CancelledError:
            self._discard_pending(request_id, future)
            await self._cancel_and_shutdown(request_id, "cancelled")
            raise
        except BaseException:
            self._discard_pending(request_id, future)
            raise
        loop = asyncio.get_running_loop()
        wrapped = asyncio.wrap_future(future, loop=loop)
        try:
            return await asyncio.wait_for(wrapped, timeout=timeout)
        except TimeoutError:
            self._discard_pending(request_id, future)
            await self._cancel_and_shutdown(request_id, "timeout")
            raise TransportTimeout("transport_timeout") from None
        except asyncio.CancelledError:
            self._discard_pending(request_id, future)
            await self._cancel_and_shutdown(request_id, "cancelled")
            raise
        except BaseException:
            self._discard_pending(request_id, future)
            raise


def _create_process(
    key: _ProcessKey,
    command: str,
    args: list[str],
    cwd: str | None,
    max_response_bytes: int,
) -> _StdioProcess:
    home = _create_isolated_home()
    try:
        process = _spawn_stdio_process(
            command, args, cwd=cwd, env=_environment(home)
        )
    except OSError:
        shutil.rmtree(home, ignore_errors=True)
        raise TransportUnavailable("transport_unavailable") from None
    if getattr(process, "stdin", None) is None or (
        getattr(process, "stdout", None) is None
    ):
        _kill_process(process)
        try:
            process.wait(timeout=2.0)
        except (OSError, subprocess.TimeoutExpired):
            pass
        shutil.rmtree(home, ignore_errors=True)
        raise TransportUnavailable("transport_unavailable")
    return _StdioProcess(
        key=key,
        process=process,
        home=home,
        max_response_bytes=max_response_bytes,
    )


def _cache_for(integration_id: str) -> ResponseCache:
    with _CACHE_LOCK:
        cache = _RESPONSE_CACHES.get(integration_id)
        if cache is None:
            cache = ResponseCache()
            _RESPONSE_CACHES[integration_id] = cache
        return cache


def _serialized_size(value: object) -> int:
    try:
        return len(
            json.dumps(
                value,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
        )
    except (TypeError, ValueError) as exc:
        raise TransportUnavailable("transport_invalid_response") from exc


def _supported_versions(failure: JsonRpcFailure) -> list[str]:
    data = failure.data
    if not isinstance(data, Mapping):
        return []
    supported = data.get("supported")
    if not isinstance(supported, list):
        return []
    return [item for item in supported if isinstance(item, str)]


def _discover_outcome(
    result: Mapping[str, object],
) -> Literal["latest", "legacy"]:
    try:
        validate_result_type(result, method="server/discover")
    except TransportUnavailable as exc:
        raise _InvalidDiscoverResult from exc
    supported = result.get("supportedVersions")
    capabilities = result.get("capabilities")
    if not isinstance(supported, list) or not all(
        isinstance(version, str) for version in supported
    ):
        raise _InvalidDiscoverResult
    if not isinstance(capabilities, Mapping):
        raise _InvalidDiscoverResult
    if PROTOCOL_VERSION_LATEST in supported:
        return "latest"
    if any(version in LEGACY_PROTOCOL_VERSIONS for version in supported):
        return "legacy"
    raise TransportUnavailable("unsupported_protocol_version")


class StdioTransport:
    """Persistent STDIO MCP client using a verified executable and argument list.

    The command is executed directly (never through a shell) with a minimal
    environment and an isolated temporary home so secrets cannot leak to the
    MCP process (ADR-006, ADR-044, SECURITY). One child process is kept per
    integration and reused between requests; process I/O runs in worker
    threads because Windows reload mode uses a SelectorEventLoop that cannot
    create asyncio subprocesses.
    """

    supports_tool_schema = True
    supports_list_tools_bypass = True

    def __init__(
        self,
        integration: Integration,
        *,
        command_allowlist: frozenset[str],
        cwd_allowlist: frozenset[str] = frozenset(),
        timeout: float = 10.0,
        max_concurrency: int = 1,
        max_response_bytes: int = MAX_MCP_RESPONSE_BYTES,
    ) -> None:
        if integration.kind is not IntegrationKind.MCP_STDIO:
            raise ValueError("stdio_transport_requires_stdio_integration")
        command = integration.command
        if not command or command not in command_allowlist:
            raise ValueError("command_not_allowed")
        if max_concurrency < 1:
            raise ValueError("invalid_concurrency")
        if max_response_bytes < 1:
            raise ValueError("invalid_response_limit")
        if integration.cwd is not None:
            validate_cwd_runtime(integration.cwd, cwd_allowlist)
        self._integration_id = integration.id
        self.command = command
        self.args = list(integration.args)
        self.cwd = integration.cwd
        self._timeout = timeout
        self._max_response_bytes = max_response_bytes
        # STDIO is always serialized to one in-flight request per transport.
        self._semaphore = asyncio.Semaphore(1)

    @staticmethod
    def _environment(isolated_home: str | None = None) -> dict[str, str]:
        home = (
            isolated_home
            if isolated_home is not None
            else _create_isolated_home()
        )
        return _environment(home)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: object,
    ) -> None:
        del exc_type, exc, tb
        await self.close()

    def _process_key(self) -> _ProcessKey:
        return (
            self._integration_id,
            self.command,
            tuple(self.args),
            self.cwd or "",
        )

    def _cache_endpoint(self) -> str:
        return f"stdio:{self._integration_id}"

    async def _get_process(self) -> _StdioProcess:
        key = self._process_key()
        with _REGISTRY_LOCK:
            existing = _STDIO_PROCESSES.get(key)
            if existing is not None:
                if existing.alive:
                    return existing
                _STDIO_PROCESSES.pop(key, None)
        created = _create_process(
            key,
            self.command,
            list(self.args),
            self.cwd,
            self._max_response_bytes,
        )
        close_created = False
        with _REGISTRY_LOCK:
            existing = _STDIO_PROCESSES.get(key)
            if existing is not None and existing.alive:
                winner = existing
                close_created = True
            else:
                _STDIO_PROCESSES[key] = created
                winner = created
        if close_created:
            await asyncio.to_thread(created.shutdown_sync, grace=0.0)
        return winner

    async def _replacement_process(
        self, process: _StdioProcess
    ) -> _StdioProcess:
        if process.alive and process.era is None:
            return process
        return await self._get_process()

    async def _legacy_initialize(self, process: _StdioProcess) -> None:
        response = await process.request(
            "initialize",
            legacy_initialize_params(PROTOCOL_VERSION_LEGACY),
            timeout=self._timeout,
        )
        if response.failure is not None:
            code = response.failure.code
            raise TransportUnavailable(
                jsonrpc_error_code_to_transport_code(code),
                jsonrpc_code=code,
            )
        result = response.result
        if result is None:
            raise TransportUnavailable("transport_invalid_response")
        validate_result_type(result, method="initialize")
        version = result.get("protocolVersion")
        if not isinstance(version, str):
            raise TransportUnavailable("transport_invalid_response")
        if version not in LEGACY_PROTOCOL_VERSIONS:
            raise TransportUnavailable("unsupported_protocol_version")
        await asyncio.to_thread(
            process.send_notification, "notifications/initialized"
        )
        process.era = "legacy"
        process.version = version

    async def _ensure_era(self, process: _StdioProcess) -> _StdioProcess:
        if process.era is not None:
            return process
        discover_params: dict[str, object] = {
            "_meta": latest_meta(PROTOCOL_VERSION_LATEST)
        }
        current = process
        attempts = 0
        while True:
            attempts += 1
            try:
                response = await current.request(
                    "server/discover",
                    discover_params,
                    timeout=self._timeout,
                )
            except TransportUnavailable:
                current = await self._replacement_process(current)
                await self._legacy_initialize(current)
                return current
            failure = response.failure
            if failure is not None:
                if failure.code == MCP_UNSUPPORTED_PROTOCOL_VERSION:
                    supported = _supported_versions(failure)
                    if PROTOCOL_VERSION_LATEST in supported and attempts == 1:
                        continue
                    if any(
                        version in LEGACY_PROTOCOL_VERSIONS
                        for version in supported
                    ):
                        await self._legacy_initialize(current)
                        return current
                    raise TransportUnavailable(
                        "unsupported_protocol_version",
                        jsonrpc_code=failure.code,
                    )
                if failure.code in (
                    MCP_HEADER_MISMATCH,
                    MCP_MISSING_REQUIRED_CLIENT_CAPABILITY,
                ):
                    current.era = "latest"
                    current.version = PROTOCOL_VERSION_LATEST
                    raise TransportUnavailable(
                        jsonrpc_error_code_to_transport_code(failure.code),
                        jsonrpc_code=failure.code,
                    )
                await self._legacy_initialize(current)
                return current
            result = response.result
            if result is None:
                await self._legacy_initialize(current)
                return current
            try:
                outcome = _discover_outcome(result)
            except _InvalidDiscoverResult:
                await self._legacy_initialize(current)
                return current
            if outcome == "latest":
                current.era = "latest"
                current.version = PROTOCOL_VERSION_LATEST
                return current
            await self._legacy_initialize(current)
            return current

    async def _call_raw(
        self,
        process: _StdioProcess,
        method: str,
        params: Mapping[str, object] | None = None,
    ) -> JsonRpcResponse:
        request_params: dict[str, object] = (
            dict(params) if params is not None else {}
        )
        if process.era == "latest":
            request_params["_meta"] = latest_meta(process.version)
        return await process.request(
            method, request_params, timeout=self._timeout
        )

    async def _send_request(
        self,
        process: _StdioProcess,
        method: str,
        params: Mapping[str, object] | None = None,
    ) -> Mapping[str, object]:
        response = await self._call_raw(process, method, params)
        if response.failure is not None:
            code = response.failure.code
            if code == MCP_UNSUPPORTED_PROTOCOL_VERSION:
                process.invalidate_era()
            raise TransportUnavailable(
                jsonrpc_error_code_to_transport_code(code),
                jsonrpc_code=code,
            )
        result = response.result
        if result is None:
            raise TransportUnavailable("transport_invalid_response")
        return result

    async def list_tools(
        self, *, bypass_cache: bool = False
    ) -> list[dict[str, object]]:
        async with self._semaphore:
            process = await self._get_process()
            process = await self._ensure_era(process)
            cache = _cache_for(str(self._integration_id))
            endpoint = self._cache_endpoint()
            collected: list[dict[str, object]] = []
            total_size = 0
            cursor: str | None = None
            pages = 0
            while True:
                if pages >= MAX_TOOLS_LIST_PAGES:
                    raise TransportUnavailable("response_too_large")
                pages += 1
                page_params: dict[str, object] | None = (
                    {"cursor": cursor} if cursor is not None else None
                )
                cache_key = ResponseCache.key(
                    endpoint=endpoint,
                    protocol_version=process.version,
                    method="tools/list",
                    params=page_params,
                    auth_context_key=None,
                )
                result: Mapping[str, object] | None = None
                if not bypass_cache:
                    cached = cache.get(cache_key)
                    if isinstance(cached, Mapping):
                        result = cast("Mapping[str, object]", cached)
                if result is None:
                    response = await self._call_raw(
                        process, "tools/list", page_params
                    )
                    if response.failure is not None:
                        code = response.failure.code
                        if code == MCP_UNSUPPORTED_PROTOCOL_VERSION:
                            process.invalidate_era()
                        raise TransportUnavailable(
                            jsonrpc_error_code_to_transport_code(code),
                            jsonrpc_code=code,
                        )
                    if response.result is None:
                        raise TransportUnavailable(
                            "transport_invalid_response"
                        )
                    result = response.result
                    ttl_ms, _scope = ResponseCache.parse_hints(result)
                    cache.put(cache_key, dict(result), ttl_ms=ttl_ms)
                validate_result_type(result, method="tools/list")
                total_size += _serialized_size(result)
                if total_size > 4 * self._max_response_bytes:
                    raise TransportUnavailable("response_too_large")
                raw_tools = result.get("tools")
                if not isinstance(raw_tools, list):
                    raise TransportUnavailable("transport_invalid_response")
                if len(collected) + len(raw_tools) > MAX_TOOLS_COUNT:
                    raise TransportUnavailable("response_too_large")
                for item in raw_tools:
                    if not isinstance(item, dict):
                        raise TransportUnavailable(
                            "transport_invalid_response"
                        )
                    collected.append(dict(item))
                if "nextCursor" not in result:
                    break
                next_cursor = result["nextCursor"]
                if not isinstance(next_cursor, str):
                    raise TransportUnavailable("transport_invalid_response")
                cursor = next_cursor
            return collected

    async def list_widgets(self) -> list[dict[str, object]]:
        async with self._semaphore:
            process = await self._get_process()
            process = await self._ensure_era(process)
            response = await self._call_raw(process, "widgets/list")
            if response.failure is not None:
                code = response.failure.code
                if code in _WIDGET_UNSUPPORTED_CODES:
                    return []
                raise TransportUnavailable(
                    jsonrpc_error_code_to_transport_code(code),
                    jsonrpc_code=code,
                )
            result = response.result
            if result is None:
                raise TransportUnavailable("transport_invalid_response")
            validate_result_type(result, method="widgets/list")
            raw_widgets = result.get("widgets")
            if not isinstance(raw_widgets, list):
                raise TransportUnavailable("transport_invalid_response")
            widgets: list[dict[str, object]] = []
            for item in raw_widgets:
                if not isinstance(item, dict):
                    raise TransportUnavailable("transport_invalid_response")
                widgets.append(dict(item))
            return widgets

    async def _list_collection(
        self,
        method: str,
        key: str,
        *,
        max_count: int,
        max_pages: int,
        bypass_cache: bool = False,
    ) -> list[dict[str, object]]:
        async with self._semaphore:
            process = await self._get_process()
            process = await self._ensure_era(process)
            cache = _cache_for(str(self._integration_id))
            endpoint = self._cache_endpoint()
            collected: list[dict[str, object]] = []
            total_size = 0
            cursor: str | None = None
            pages = 0
            while True:
                if pages >= max_pages:
                    raise TransportUnavailable("response_too_large")
                pages += 1
                page_params: dict[str, object] | None = (
                    {"cursor": cursor} if cursor is not None else None
                )
                cache_key = ResponseCache.key(
                    endpoint=endpoint,
                    protocol_version=process.version,
                    method=method,
                    params=page_params,
                    auth_context_key=None,
                )
                result: Mapping[str, object] | None = None
                if not bypass_cache:
                    cached = cache.get(cache_key)
                    if isinstance(cached, Mapping):
                        result = cast("Mapping[str, object]", cached)
                if result is None:
                    response = await self._call_raw(process, method, page_params)
                    if response.failure is not None:
                        code = response.failure.code
                        if code == MCP_UNSUPPORTED_PROTOCOL_VERSION:
                            process.invalidate_era()
                        raise TransportUnavailable(
                            jsonrpc_error_code_to_transport_code(code),
                            jsonrpc_code=code,
                        )
                    if response.result is None:
                        raise TransportUnavailable("transport_invalid_response")
                    result = response.result
                    ttl_ms, _scope = ResponseCache.parse_hints(result)
                    cache.put(cache_key, dict(result), ttl_ms=ttl_ms)
                validate_result_type(result, method=method)
                total_size += _serialized_size(result)
                if total_size > 4 * self._max_response_bytes:
                    raise TransportUnavailable("response_too_large")
                raw_items = result.get(key)
                if not isinstance(raw_items, list):
                    raise TransportUnavailable("transport_invalid_response")
                if len(collected) + len(raw_items) > max_count:
                    raise TransportUnavailable("response_too_large")
                for item in raw_items:
                    if not isinstance(item, dict):
                        raise TransportUnavailable("transport_invalid_response")
                    collected.append(dict(item))
                if "nextCursor" not in result:
                    break
                next_cursor = result["nextCursor"]
                if not isinstance(next_cursor, str):
                    raise TransportUnavailable("transport_invalid_response")
                cursor = next_cursor
            return collected

    async def list_prompts(self, *, bypass_cache: bool = False) -> list[dict[str, object]]:
        return await self._list_collection(
            "prompts/list",
            "prompts",
            max_count=MAX_PROMPTS_COUNT,
            max_pages=MAX_PROMPTS_LIST_PAGES,
            bypass_cache=bypass_cache,
        )

    async def list_resources(self, *, bypass_cache: bool = False) -> list[dict[str, object]]:
        return await self._list_collection(
            "resources/list",
            "resources",
            max_count=MAX_RESOURCES_COUNT,
            max_pages=MAX_PROMPTS_LIST_PAGES,
            bypass_cache=bypass_cache,
        )

    async def list_resource_templates(
        self, *, bypass_cache: bool = False
    ) -> list[dict[str, object]]:
        return await self._list_collection(
            "resources/templates/list",
            "resourceTemplates",
            max_count=MAX_RESOURCE_TEMPLATES_COUNT,
            max_pages=MAX_PROMPTS_LIST_PAGES,
            bypass_cache=bypass_cache,
        )

    async def get_prompt(
        self, name: str, arguments: Mapping[str, str]
    ) -> MCPPromptResult:
        async with self._semaphore:
            process = await self._get_process()
            process = await self._ensure_era(process)
            result = await self._send_request(
                process,
                "prompts/get",
                {"name": name, "arguments": dict(arguments)},
            )
            return parse_get_prompt_result(result)

    async def read_resource(self, uri: str) -> MCPResourceResult:
        async with self._semaphore:
            process = await self._get_process()
            process = await self._ensure_era(process)
            result = await self._send_request(
                process,
                "resources/read",
                {"uri": uri},
            )
            return parse_read_resource_result(result)

    async def call_tool(
        self,
        name: str,
        arguments: Mapping[str, Any],
        *,
        tool_schema: Mapping[str, object] | None = None,
    ) -> MCPToolCallOutcome:
        del tool_schema
        async with self._semaphore:
            process = await self._get_process()
            process = await self._ensure_era(process)
            result = await self._send_request(
                process,
                "tools/call",
                {"name": name, "arguments": dict(arguments)},
            )
            return parse_call_tool_result(result)

    async def close(self) -> None:
        key = self._process_key()
        with _REGISTRY_LOCK:
            process = _STDIO_PROCESSES.pop(key, None)
        if process is not None:
            await asyncio.to_thread(
                process.shutdown_sync, grace=_CLOSE_GRACE_SECONDS
            )


def close_integration_transport(integration: Integration) -> None:
    """Close and remove every persistent process owned by ``integration``."""
    with _REGISTRY_LOCK:
        keys = [
            key for key in _STDIO_PROCESSES if key[0] == integration.id
        ]
        processes = [_STDIO_PROCESSES.pop(key) for key in keys]
    with _CACHE_LOCK:
        _RESPONSE_CACHES.pop(str(integration.id), None)
    for process in processes:
        process.shutdown_sync(grace=_CANCEL_GRACE_SECONDS)


def reset_stdio_processes() -> None:
    """Close all persistent STDIO processes and clear registries/caches."""
    with _REGISTRY_LOCK:
        processes = list(_STDIO_PROCESSES.values())
        _STDIO_PROCESSES.clear()
    with _CACHE_LOCK:
        _RESPONSE_CACHES.clear()
    for process in processes:
        process.shutdown_sync(grace=0.0)


def _atexit_cleanup() -> None:
    try:
        reset_stdio_processes()
    except Exception:  # noqa: BLE001 - best effort interpreter shutdown.
        return


atexit.register(_atexit_cleanup)

__all__ = [
    "StdioTransport",
    "close_integration_transport",
    "reset_stdio_processes",
    "validate_cwd_registration",
    "validate_cwd_runtime",
]
