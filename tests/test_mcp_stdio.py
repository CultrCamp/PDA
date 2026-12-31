"""Unit tests for the persistent MCP STDIO transport (MCP 2026-07-28, ADR-044)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from pda_mcp import stdio as stdio_module
from pda_mcp.model import Integration, IntegrationKind, IntegrationSource
from pda_mcp.protocol import (
    MAX_STDIO_REQUEST_BYTES,
    MAX_TOOLS_COUNT,
    MAX_TOOLS_LIST_PAGES,
    MCP_HEADER_MISMATCH,
    MCP_MISSING_REQUIRED_CLIENT_CAPABILITY,
    MCP_UNSUPPORTED_PROTOCOL_VERSION,
    PROTOCOL_VERSION_LATEST,
    PROTOCOL_VERSION_LEGACY,
    PROTOCOL_VERSION_LEGACY_ALT,
    MCPInputRequired,
    MCPToolCallOutcome,
    TransportTimeout,
    TransportUnavailable,
)
from pda_mcp.stdio import (
    StdioTransport,
    close_integration_transport,
    reset_stdio_processes,
    validate_cwd_registration,
    validate_cwd_runtime,
)

_FAKE_SERVER = r'''
import json
import os
import stat
import sys
import time

config_path = sys.argv[1]
with open(config_path, "r", encoding="utf-8") as handle:
    config = json.load(handle)
log_path = config["log"]

def log(entry):
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry) + "\n")

counter_path = config.get("counter")
start_count = 1
if counter_path:
    try:
        with open(counter_path, "r", encoding="utf-8") as handle:
            start_count = int(handle.read().strip() or "0") + 1
    except FileNotFoundError:
        start_count = 1
    with open(counter_path, "w", encoding="utf-8") as handle:
        handle.write(str(start_count))

home = os.environ.get("HOME")
home_mode = None
if home:
    try:
        home_mode = stat.S_IMODE(os.stat(home).st_mode)
    except OSError:
        home_mode = None

log({
    "event": "start",
    "pid": os.getpid(),
    "args": sys.argv[2:],
    "home": home,
    "home_exists": bool(home and os.path.isdir(home)),
    "home_mode": home_mode,
    "userprofile": os.environ.get("USERPROFILE"),
    "tmpdir": os.environ.get("TMPDIR"),
    "env_keys": sorted(os.environ.keys()),
    "start_count": start_count,
})

if config.get("stderr_banner"):
    sys.stderr.write(config["stderr_banner"])
    sys.stderr.flush()
if config.get("stderr_bytes"):
    sys.stderr.write("x" * int(config["stderr_bytes"]))
    sys.stderr.flush()

DEFAULTS = {
    "server/discover": {"result": {
        "resultType": "complete",
        "supportedVersions": ["2026-07-28", "2025-06-18"],
        "capabilities": {"tools": {}},
        "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "fake", "version": "1"}},
        "ttlMs": 0,
        "cacheScope": "private",
    }},
    "initialize": {"result": {
        "protocolVersion": "2025-06-18",
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "fake", "version": "1"},
    }},
    "tools/list": {"result": {
        "resultType": "complete",
        "tools": [{"name": "ping", "description": "ping", "inputSchema": {"type": "object"}}],
        "ttlMs": 0,
        "cacheScope": "private",
    }},
    "tools/call": {"result": {
        "resultType": "complete",
        "content": [{"type": "text", "text": "ok"}],
        "structuredContent": {"ok": True},
    }},
    "widgets/list": {"error": {"code": -32601, "message": "method not found"}},
}

handlers = dict(DEFAULTS)
handlers.update(config.get("handlers", {}))
stage_handlers = config.get("stage_handlers", {})
sequences = {}

def send_line(text):
    try:
        sys.stdout.write(text + "\n")
        sys.stdout.flush()
    except (BrokenPipeError, OSError):
        os._exit(0)

def choose_spec(method, params):
    stage = stage_handlers.get(str(start_count), {})
    if method in stage:
        spec = stage[method]
    else:
        spec = handlers.get(method)
    if spec is None:
        return None
    if "by_cursor" in spec:
        key = "none" if "cursor" not in params else str(params["cursor"])
        table = spec["by_cursor"]
        spec = table.get(key, table.get("none"))
        if spec is None:
            return None
    if "sequence" in spec:
        sequence = spec["sequence"]
        index = sequences.get(method, 0)
        sequences[method] = index + 1
        spec = sequence[min(index, len(sequence) - 1)]
    return spec

for raw in sys.stdin:
    line = raw.rstrip("\n")
    try:
        request = json.loads(line)
    except ValueError:
        log({"event": "bad_input", "raw": line[:200]})
        continue
    if not isinstance(request, dict):
        log({"event": "bad_input", "raw": line[:200]})
        continue
    log({
        "event": "request",
        "raw": line,
        "method": request.get("method"),
        "id": request.get("id"),
        "has_id": "id" in request,
        "params": request.get("params"),
        "start_count": start_count,
    })
    if "id" not in request:
        continue
    spec = choose_spec(request.get("method"), request.get("params") or {})
    if spec is None:
        continue
    if "delay" in spec:
        time.sleep(float(spec["delay"]))
    if "exit" in spec:
        os._exit(int(spec["exit"]))
    for extra in spec.get("before", []):
        send_line(extra)
    if spec.get("no_response"):
        continue
    if "raw" in spec:
        send_line(spec["raw"])
        continue
    if "result" in spec:
        message = {"jsonrpc": "2.0", "id": request["id"], "result": spec["result"]}
    elif "error" in spec:
        error_spec = spec["error"]
        error = {
            "code": error_spec["code"],
            "message": error_spec.get("message", "error"),
        }
        if "data" in error_spec:
            error["data"] = error_spec["data"]
        message = {"jsonrpc": "2.0", "id": request["id"], "error": error}
    else:
        continue
    if "response_id" in spec:
        message["id"] = spec["response_id"]
    send_line(json.dumps(message, separators=(",", ":")))
'''

_LATEST_DISCOVER = {
    "resultType": "complete",
    "supportedVersions": [PROTOCOL_VERSION_LATEST, PROTOCOL_VERSION_LEGACY],
    "capabilities": {"tools": {}},
    "_meta": {
        "io.modelcontextprotocol/serverInfo": {"name": "fake", "version": "1"}
    },
    "ttlMs": 0,
    "cacheScope": "private",
}

_LEGACY_INITIALIZE = {
    "protocolVersion": PROTOCOL_VERSION_LEGACY,
    "capabilities": {"tools": {}},
    "serverInfo": {"name": "fake", "version": "1"},
}


def _ok_tool(name: str = "alpha") -> dict[str, object]:
    return {
        "name": name,
        "description": name,
        "inputSchema": {"type": "object"},
    }


def _call_result(**overrides: object) -> dict[str, object]:
    result: dict[str, object] = {
        "resultType": "complete",
        "content": [{"type": "text", "text": "ok"}],
        "structuredContent": {"ok": True},
    }
    result.update(overrides)
    return result


def _tools_result(
    tools: list[dict[str, object]],
    *,
    next_cursor: object = None,
    ttl_ms: int = 0,
    result_type: str = "complete",
) -> dict[str, object]:
    result: dict[str, object] = {
        "resultType": result_type,
        "tools": tools,
        "ttlMs": ttl_ms,
        "cacheScope": "private",
    }
    if next_cursor is not None:
        result["nextCursor"] = next_cursor
    return result


def _write_config(tmp_path: Path, **overrides: object) -> Path:
    config: dict[str, object] = {
        "log": str(tmp_path / "requests.jsonl"),
        "counter": str(tmp_path / "counter.txt"),
    }
    config.update(overrides)
    path = tmp_path / "server.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def _integration(
    tmp_path: Path, config_path: Path, **overrides: object
) -> Integration:
    now = datetime.now(UTC)
    data: dict[str, object] = {
        "id": overrides.pop("id", None) or uuid4(),
        "owner_id": overrides.pop("owner_id", None) or uuid4(),
        "label": "stdio",
        "kind": IntegrationKind.MCP_STDIO,
        "source": IntegrationSource.USER,
        "command": sys.executable,
        "args": ("-c", _FAKE_SERVER, str(config_path)),
        "cwd": str(tmp_path),
        "enabled": True,
        "created_at": now,
        "updated_at": now,
    }
    data.update(overrides)
    return Integration.model_validate(data)


def _transport(integration: Integration, **kwargs: object) -> StdioTransport:
    return StdioTransport(
        integration,
        command_allowlist=frozenset({sys.executable}),
        **kwargs,
    )


def _log_entries(log_path: Path) -> list[dict[str, object]]:
    if not log_path.exists():
        return []
    return [
        json.loads(line)
        for line in log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _requests(
    tmp_path: Path, method: str | None = None, *, log_name: str = "requests.jsonl"
) -> list[dict[str, object]]:
    entries = [
        entry
        for entry in _log_entries(tmp_path / log_name)
        if entry.get("event") == "request"
    ]
    if method is not None:
        entries = [entry for entry in entries if entry.get("method") == method]
    return entries


def _starts(
    tmp_path: Path, *, log_name: str = "requests.jsonl"
) -> list[dict[str, object]]:
    return [
        entry
        for entry in _log_entries(tmp_path / log_name)
        if entry.get("event") == "start"
    ]


def _cancel_notifications(
    tmp_path: Path, *, log_name: str = "requests.jsonl"
) -> list[dict[str, object]]:
    return _requests(tmp_path, "notifications/cancelled", log_name=log_name)


@pytest.fixture(autouse=True)
def _reset_stdio_processes() -> Iterator[None]:
    reset_stdio_processes()
    yield
    reset_stdio_processes()


def test_cwd_validation_preserves_allowlist_and_symlink_rules(
    tmp_path: Path,
) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    inside = allowed / "inside"
    inside.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    with pytest.raises(ValueError, match="cwd_not_allowed"):
        validate_cwd_registration("relative/path", frozenset({str(allowed)}))
    assert (
        validate_cwd_registration(str(inside), frozenset({str(allowed)}))
        == str(inside)
    )
    assert validate_cwd_registration(str(inside), frozenset()) == str(inside)
    with pytest.raises(ValueError, match="cwd_not_allowed"):
        validate_cwd_registration(str(outside), frozenset({str(allowed)}))

    assert (
        validate_cwd_runtime(str(inside), frozenset({str(allowed)}))
        == str(inside)
    )
    with pytest.raises(ValueError, match="cwd_not_allowed"):
        validate_cwd_runtime(str(tmp_path / "missing"), frozenset())
    link = tmp_path / "link"
    try:
        link.symlink_to(inside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pass
    else:
        with pytest.raises(ValueError, match="cwd_not_allowed"):
            validate_cwd_runtime(str(link), frozenset())
    with pytest.raises(ValueError, match="cwd_not_allowed"):
        validate_cwd_runtime(str(outside), frozenset({str(allowed)}))


def test_constructor_enforces_kind_command_limits_and_cwd(tmp_path: Path) -> None:
    config_path = _write_config(tmp_path)
    http = _integration(
        tmp_path,
        config_path,
        kind=IntegrationKind.MCP_HTTP,
        command=None,
        args=(),
        cwd=None,
        endpoint="https://mcp.example.test/mcp",
    )
    with pytest.raises(ValueError, match="stdio_transport_requires_stdio_integration"):
        StdioTransport(http, command_allowlist=frozenset())
    denied = _integration(tmp_path, config_path, command="rm")
    with pytest.raises(ValueError, match="command_not_allowed"):
        StdioTransport(denied, command_allowlist=frozenset({"python"}))
    valid = _integration(tmp_path, config_path)
    with pytest.raises(ValueError, match="invalid_response_limit"):
        _transport(valid, max_response_bytes=0)
    with pytest.raises(ValueError, match="invalid_concurrency"):
        _transport(valid, max_concurrency=0)
    missing = _integration(tmp_path, config_path, cwd=str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="cwd_not_allowed"):
        _transport(missing)
    assert StdioTransport.supports_tool_schema is True
    assert StdioTransport.supports_list_tools_bypass is True


def test_spawn_helper_uses_pipes_no_shell_and_posix_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, object] = {}

    def fake_popen(args: object, **kwargs: object) -> object:
        captured["args"] = args
        captured["kwargs"] = kwargs
        raise OSError("boom")

    monkeypatch.setattr(stdio_module.subprocess, "Popen", fake_popen)
    with pytest.raises(OSError):
        stdio_module._spawn_stdio_process(
            "python", ["a", "b"], cwd=None, env={"HOME": "x"}
        )
    assert captured["args"] == ["python", "a", "b"]
    kwargs = captured["kwargs"]
    assert isinstance(kwargs, dict)
    assert kwargs["stdin"] is stdio_module.subprocess.PIPE
    assert kwargs["stdout"] is stdio_module.subprocess.PIPE
    assert kwargs["stderr"] is stdio_module.subprocess.PIPE
    assert kwargs["bufsize"] == 0
    assert "shell" not in kwargs
    if os.name != "nt":
        assert kwargs["start_new_session"] is True
    else:
        assert "start_new_session" not in kwargs


def test_latest_discovery_correlates_responses_and_reuses_process(
    tmp_path: Path,
) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "tools/list": {
                "result": _tools_result(
                    [_ok_tool("alpha"), _ok_tool("beta")]
                ),
                "before": [
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "method": "notifications/progress",
                            "params": {"progress": 1},
                        }
                    ),
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 999,
                            "result": {"stale": True},
                        }
                    ),
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 500,
                            "method": "roots/list",
                        }
                    ),
                ],
            },
            "tools/call": {"result": _call_result()},
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        tools = await transport.list_tools()
        assert [tool["name"] for tool in tools] == ["alpha", "beta"]
        outcome = await transport.call_tool("alpha", {"q": "x"})
        assert isinstance(outcome, MCPToolCallOutcome)
        assert outcome.is_error is False
        assert outcome.has_structured_content is True
        assert outcome.structured_content == {"ok": True}
        assert outcome.content == ({"type": "text", "text": "ok"},)
        await transport.call_tool("alpha", {})

    asyncio.run(exercise())
    starts = _starts(tmp_path)
    assert len(starts) == 1
    discover = _requests(tmp_path, "server/discover")
    assert len(discover) == 1
    params = discover[0]["params"]
    assert isinstance(params, dict)
    assert params["_meta"]["io.modelcontextprotocol/protocolVersion"] == (
        PROTOCOL_VERSION_LATEST
    )
    tools_requests = _requests(tmp_path, "tools/list")
    assert len(tools_requests) == 1
    raw = tools_requests[0]["raw"]
    assert isinstance(raw, str)
    assert "\n" not in raw
    assert " " not in raw
    call_requests = _requests(tmp_path, "tools/call")
    assert len(call_requests) == 2
    for request in call_requests:
        call_params = request["params"]
        assert isinstance(call_params, dict)
        assert call_params["_meta"]["io.modelcontextprotocol/protocolVersion"] == (
            PROTOCOL_VERSION_LATEST
        )
    ids = [request["id"] for request in _requests(tmp_path) if request.get("has_id")]
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)


def test_discover_32022_retries_latest_with_new_id(tmp_path: Path) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "server/discover": {
                "sequence": [
                    {
                        "error": {
                            "code": MCP_UNSUPPORTED_PROTOCOL_VERSION,
                            "data": {
                                "supported": [PROTOCOL_VERSION_LATEST],
                                "requested": PROTOCOL_VERSION_LATEST,
                            },
                        }
                    },
                    {"result": _LATEST_DISCOVER},
                ]
            }
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        tools = await transport.list_tools()
        assert [tool["name"] for tool in tools] == ["ping"]

    asyncio.run(exercise())
    discover = _requests(tmp_path, "server/discover")
    assert len(discover) == 2
    assert discover[0]["id"] != discover[1]["id"]
    tools_request = _requests(tmp_path, "tools/list")[0]
    params = tools_request["params"]
    assert isinstance(params, dict)
    assert params["_meta"]["io.modelcontextprotocol/protocolVersion"] == (
        PROTOCOL_VERSION_LATEST
    )


def test_discover_32022_with_legacy_supported_falls_back_to_initialize(
    tmp_path: Path,
) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "server/discover": {
                "error": {
                    "code": MCP_UNSUPPORTED_PROTOCOL_VERSION,
                    "data": {"supported": [PROTOCOL_VERSION_LEGACY]},
                }
            },
            "initialize": {
                "result": {
                    **_LEGACY_INITIALIZE,
                    "protocolVersion": PROTOCOL_VERSION_LEGACY_ALT,
                }
            },
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        assert [t["name"] for t in await transport.list_tools()] == ["ping"]

    asyncio.run(exercise())
    initialize = _requests(tmp_path, "initialize")
    assert len(initialize) == 1
    init_params = initialize[0]["params"]
    assert isinstance(init_params, dict)
    assert init_params["protocolVersion"] == PROTOCOL_VERSION_LEGACY
    assert "_meta" not in init_params
    initialized = _requests(tmp_path, "notifications/initialized")
    assert len(initialized) == 1
    assert initialized[0]["has_id"] is False
    tools_request = _requests(tmp_path, "tools/list")[0]
    tools_params = tools_request["params"]
    assert isinstance(tools_params, dict)
    assert "_meta" not in tools_params


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (MCP_HEADER_MISMATCH, "header_mismatch"),
        (MCP_MISSING_REQUIRED_CLIENT_CAPABILITY, "missing_client_capability"),
    ],
)
def test_discover_latest_mcp_errors_do_not_fall_back_to_legacy(
    tmp_path: Path, code: int, expected: str
) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "server/discover": {"error": {"code": code, "message": "m"}},
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.list_tools()
        assert excinfo.value.code == expected
        assert excinfo.value.jsonrpc_code == code

    asyncio.run(exercise())
    assert _requests(tmp_path, "initialize") == []


def test_discover_other_jsonrpc_error_falls_back_to_initialize(
    tmp_path: Path,
) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "server/discover": {
                "error": {"code": -32601, "message": "method not found"}
            }
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        assert [t["name"] for t in await transport.list_tools()] == ["ping"]

    asyncio.run(exercise())
    assert len(_requests(tmp_path, "initialize")) == 1
    tools_request = _requests(tmp_path, "tools/list")[0]
    params = tools_request["params"]
    assert isinstance(params, dict)
    assert "_meta" not in params


def test_discover_unsupported_versions_fail_without_legacy_fallback(
    tmp_path: Path,
) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "server/discover": {
                "result": {
                    "resultType": "complete",
                    "supportedVersions": ["2024-11-05"],
                    "capabilities": {"tools": {}},
                }
            }
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        with pytest.raises(
            TransportUnavailable, match="unsupported_protocol_version"
        ):
            await transport.list_tools()

    asyncio.run(exercise())
    assert _requests(tmp_path, "initialize") == []


def test_discover_32022_with_only_deprecated_supported_fails(
    tmp_path: Path,
) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "server/discover": {
                "error": {
                    "code": MCP_UNSUPPORTED_PROTOCOL_VERSION,
                    "data": {"supported": ["2024-11-05"]},
                }
            }
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        with pytest.raises(
            TransportUnavailable, match="unsupported_protocol_version"
        ):
            await transport.list_tools()

    asyncio.run(exercise())
    assert _requests(tmp_path, "initialize") == []


def test_discover_timeout_cancels_restarts_process_and_uses_legacy(
    tmp_path: Path,
) -> None:
    counter = tmp_path / "counter.txt"
    config_path = _write_config(
        tmp_path,
        counter=str(counter),
        stage_handlers={
            "1": {"server/discover": {"no_response": True}},
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration, timeout=0.3)
        assert [t["name"] for t in await transport.list_tools()] == ["ping"]

    asyncio.run(exercise())
    starts = _starts(tmp_path)
    assert len(starts) == 2
    assert starts[0]["home"] != starts[1]["home"]
    assert not Path(str(starts[0]["home"])).exists()
    discover = _requests(tmp_path, "server/discover")
    assert len(discover) == 1
    assert discover[0]["start_count"] == 1
    cancel = _cancel_notifications(tmp_path)
    assert len(cancel) == 1
    cancel_params = cancel[0]["params"]
    assert isinstance(cancel_params, dict)
    assert cancel_params["reason"] == "timeout"
    assert cancel_params["requestId"] == discover[0]["id"]
    initialize = _requests(tmp_path, "initialize")
    assert len(initialize) == 1
    assert initialize[0]["start_count"] == 2


@pytest.mark.parametrize("version", ["2024-11-05", "1999-01-01"])
def test_legacy_initialize_rejects_deprecated_or_unknown_version(
    tmp_path: Path, version: str
) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "server/discover": {
                "error": {"code": -32601, "message": "method not found"}
            },
            "initialize": {
                "result": {
                    **_LEGACY_INITIALIZE,
                    "protocolVersion": version,
                }
            },
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        with pytest.raises(
            TransportUnavailable, match="unsupported_protocol_version"
        ):
            await transport.list_tools()

    asyncio.run(exercise())
    assert _requests(tmp_path, "notifications/initialized") == []


def test_request_timeout_sends_cancel_kills_process_and_next_call_restarts(
    tmp_path: Path,
) -> None:
    config_path = _write_config(
        tmp_path,
        stage_handlers={
            "1": {"tools/call": {"no_response": True}},
            "2": {"tools/call": {"result": _call_result()}},
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration, timeout=0.25)
        with pytest.raises(TransportTimeout) as excinfo:
            await transport.call_tool("alpha", {})
        assert excinfo.value.code == "transport_timeout"
        first_home = Path(str(_starts(tmp_path)[0]["home"]))
        assert not first_home.exists()
        outcome = await transport.call_tool("alpha", {})
        assert outcome.structured_content == {"ok": True}

    asyncio.run(exercise())
    starts = _starts(tmp_path)
    assert len(starts) == 2
    assert starts[0]["home"] != starts[1]["home"]
    calls = _requests(tmp_path, "tools/call")
    assert len(calls) == 2
    assert calls[0]["start_count"] == 1
    assert calls[1]["start_count"] == 2
    cancel = _cancel_notifications(tmp_path)
    assert len(cancel) == 1
    cancel_params = cancel[0]["params"]
    assert isinstance(cancel_params, dict)
    assert cancel_params == {"requestId": calls[0]["id"], "reason": "timeout"}
    assert len(_requests(tmp_path, "server/discover")) == 2


def test_request_cancellation_sends_cancel_and_cleans_process(
    tmp_path: Path,
) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={"tools/call": {"no_response": True}},
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration, timeout=30.0)
        task = asyncio.create_task(transport.call_tool("alpha", {}))
        deadline = asyncio.get_running_loop().time() + 5.0
        while not _requests(tmp_path, "tools/call"):
            if asyncio.get_running_loop().time() > deadline:
                raise AssertionError("tools/call was never sent")
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        first_home = Path(str(_starts(tmp_path)[0]["home"]))
        assert not first_home.exists()
        await transport.list_tools()

    asyncio.run(exercise())
    cancel = _cancel_notifications(tmp_path)
    assert len(cancel) == 1
    cancel_params = cancel[0]["params"]
    assert isinstance(cancel_params, dict)
    assert cancel_params["reason"] == "cancelled"
    assert cancel_params["requestId"] == _requests(tmp_path, "tools/call")[0]["id"]
    assert len(_starts(tmp_path)) == 2


def test_unexpected_exit_fails_call_and_next_request_restarts_without_retry(
    tmp_path: Path,
) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "tools/call": {
                "sequence": [
                    {"exit": 3},
                    {"result": _call_result()},
                ]
            }
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration, timeout=5.0)
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.call_tool("alpha", {})
        assert excinfo.value.code == "transport_unavailable"
        assert [t["name"] for t in await transport.list_tools()] == ["ping"]

    asyncio.run(exercise())
    starts = _starts(tmp_path)
    assert len(starts) == 2
    assert len(_requests(tmp_path, "tools/call")) == 1
    assert len(_requests(tmp_path, "server/discover")) == 2


def test_stderr_is_drained_and_never_parsed(tmp_path: Path) -> None:
    config_path = _write_config(
        tmp_path,
        stderr_banner=(
            '{"jsonrpc":"2.0","id":1,"result":{"evil":true}}\n'
            "not json at all\n"
        ),
        stderr_bytes=200_000,
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration, timeout=5.0)
        assert [t["name"] for t in await transport.list_tools()] == ["ping"]

    asyncio.run(exercise())


def test_environment_is_minimal_isolated_and_cleaned(tmp_path: Path) -> None:
    config_path = _write_config(tmp_path)
    monkeypatch = pytest.MonkeyPatch()
    try:
        monkeypatch.setenv("PDA_SECRET_TEST", "secret-value")
        monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-value")
        weird = ("; rm -rf /", "$(touch pwned)", "| cat /etc/passwd", "a b")
        integration = _integration(
            tmp_path,
            config_path,
            args=("-c", _FAKE_SERVER, str(config_path), *weird),
        )

        async def exercise() -> None:
            transport = _transport(integration)
            assert [t["name"] for t in await transport.list_tools()] == ["ping"]

        asyncio.run(exercise())
        reset_stdio_processes()
    finally:
        monkeypatch.undo()
    start = _starts(tmp_path)[0]
    assert start["args"] == list(weird)
    home = str(start["home"])
    assert start["home_exists"] is True
    assert home != os.environ.get("HOME")
    assert start["userprofile"] == home
    assert start["tmpdir"] == home
    env_keys = set(start["env_keys"])  # type: ignore[arg-type]
    assert "PDA_SECRET_TEST" not in env_keys
    assert "OPENAI_API_KEY" not in env_keys
    for key in (
        "HOME",
        "USERPROFILE",
        "XDG_CONFIG_HOME",
        "XDG_CACHE_HOME",
        "XDG_DATA_HOME",
        "TMPDIR",
        "TEMP",
        "TMP",
    ):
        assert key in env_keys
    if os.name != "nt":
        assert start["home_mode"] == 0o700
    assert not Path(home).exists()


def test_request_size_cap_and_single_line_ndjson(tmp_path: Path) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={"tools/call": {"result": _call_result()}},
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        with pytest.raises(TransportUnavailable, match="request_too_large"):
            await transport.call_tool(
                "alpha", {"data": "x" * (MAX_STDIO_REQUEST_BYTES + 1)}
            )
        assert _requests(tmp_path, "tools/call") == []
        outcome = await transport.call_tool(
            "alpha", {"text": "line1\nline2\rline3"}
        )
        assert outcome.structured_content == {"ok": True}

    asyncio.run(exercise())
    calls = _requests(tmp_path, "tools/call")
    assert len(calls) == 1
    raw = calls[0]["raw"]
    assert isinstance(raw, str)
    assert "\n" not in raw
    assert "\r" not in raw
    params = calls[0]["params"]
    assert isinstance(params, dict)
    assert params["arguments"] == {"text": "line1\nline2\rline3"}


def test_oversized_response_kills_process_and_evicts(tmp_path: Path) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "tools/list": {
                "result": _tools_result(
                    [
                        {
                            "name": "big",
                            "description": "x" * 2048,
                            "inputSchema": {"type": "object"},
                        }
                    ]
                )
            }
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration, max_response_bytes=64)
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await transport.list_tools()

    asyncio.run(exercise())
    start = _starts(tmp_path)[0]
    assert not Path(str(start["home"])).exists()
    assert not stdio_module._STDIO_PROCESSES


def test_invalid_json_line_fails_pending_and_restarts(tmp_path: Path) -> None:
    config_path = _write_config(
        tmp_path,
        stage_handlers={
            "1": {"tools/list": {"raw": "not json"}},
            "2": {
                "tools/list": {
                    "result": _tools_result([_ok_tool("recovered")])
                }
            },
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        with pytest.raises(
            TransportUnavailable, match="transport_invalid_response"
        ):
            await transport.list_tools()
        assert [t["name"] for t in await transport.list_tools()] == ["recovered"]

    asyncio.run(exercise())
    starts = _starts(tmp_path)
    assert len(starts) == 2
    assert not Path(str(starts[0]["home"])).exists()


def test_list_tools_pagination_handles_empty_string_cursor(tmp_path: Path) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "tools/list": {
                "sequence": [
                    {
                        "result": _tools_result(
                            [_ok_tool("a")], next_cursor=""
                        )
                    },
                    {
                        "result": _tools_result(
                            [_ok_tool("b")], next_cursor="page-2"
                        )
                    },
                    {"result": _tools_result([_ok_tool("c")])},
                ]
            }
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        tools = await transport.list_tools()
        assert [tool["name"] for tool in tools] == ["a", "b", "c"]

    asyncio.run(exercise())
    requests = _requests(tmp_path, "tools/list")
    assert len(requests) == 3
    params = [request["params"] for request in requests]
    assert all(isinstance(item, dict) for item in params)
    assert "cursor" not in params[0]
    assert params[1]["cursor"] == ""
    assert params[2]["cursor"] == "page-2"


def test_list_tools_jsonrpc_error_is_not_empty_list(tmp_path: Path) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "tools/list": {
                "error": {"code": -32601, "message": "method not found"}
            }
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.list_tools()
        assert excinfo.value.code == "method_not_found"
        assert excinfo.value.jsonrpc_code == -32601

    asyncio.run(exercise())


@pytest.mark.parametrize("result_type", ["input_required", "unknown"])
def test_list_tools_rejects_non_complete_result_types(
    tmp_path: Path, result_type: str
) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "tools/list": {
                "result": _tools_result(
                    [_ok_tool("a")], result_type=result_type
                )
            }
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        with pytest.raises(
            TransportUnavailable, match="transport_invalid_response"
        ):
            await transport.list_tools()

    asyncio.run(exercise())


def test_list_tools_caps_pages_count_and_total_size(tmp_path: Path) -> None:
    pages_config = _write_config(
        tmp_path,
        handlers={
            "tools/list": {
                "result": _tools_result([], next_cursor="again")
            }
        },
    )
    pages_integration = _integration(tmp_path, pages_config)

    async def exercise_pages() -> None:
        transport = _transport(pages_integration)
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await transport.list_tools()

    asyncio.run(exercise_pages())
    assert len(_requests(tmp_path, "tools/list")) == MAX_TOOLS_LIST_PAGES

    reset_stdio_processes()
    count_dir = tmp_path / "count"
    count_dir.mkdir()
    count_config = _write_config(
        count_dir,
        handlers={
            "tools/list": {
                "result": _tools_result(
                    [_ok_tool(f"t{index}") for index in range(MAX_TOOLS_COUNT + 1)]
                )
            }
        },
    )
    count_integration = _integration(count_dir, count_config)

    async def exercise_count() -> None:
        transport = _transport(count_integration)
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await transport.list_tools()

    asyncio.run(exercise_count())

    reset_stdio_processes()
    size_dir = tmp_path / "size"
    size_dir.mkdir()
    big_tool = {
        "name": "big",
        "description": "x" * 600,
        "inputSchema": {"type": "object"},
    }
    size_config = _write_config(
        size_dir,
        handlers={
            "tools/list": {
                "result": _tools_result([big_tool], next_cursor="more")
            }
        },
    )
    size_integration = _integration(size_dir, size_config)

    async def exercise_size() -> None:
        transport = _transport(size_integration, max_response_bytes=1024)
        with pytest.raises(TransportUnavailable, match="response_too_large"):
            await transport.list_tools()

    asyncio.run(exercise_size())
    size_requests = _requests(size_dir, "tools/list")
    assert 1 <= len(size_requests) <= 6


def test_list_widgets_handles_unsupported_and_errors(tmp_path: Path) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "widgets/list": {
                "sequence": [
                    {"error": {"code": -32601, "message": "not found"}},
                    {"error": {"code": -32000, "message": "legacy"}},
                    {
                        "result": {
                            "resultType": "complete",
                            "widgets": [
                                {"widget_id": "card", "mode": "template"}
                            ],
                        }
                    },
                    {"error": {"code": -32603, "message": "internal"}},
                ]
            }
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        assert await transport.list_widgets() == []
        assert await transport.list_widgets() == []
        assert await transport.list_widgets() == [
            {"widget_id": "card", "mode": "template"}
        ]
        with pytest.raises(TransportUnavailable) as excinfo:
            await transport.list_widgets()
        assert excinfo.value.code == "server_error"

    asyncio.run(exercise())


def test_list_tools_cache_respects_ttl_and_bypass(tmp_path: Path) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "tools/list": {
                "result": _tools_result(
                    [_ok_tool("cached")], ttl_ms=60_000
                )
            }
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        first = _transport(integration)
        assert [t["name"] for t in await first.list_tools()] == ["cached"]
        second = _transport(integration)
        assert [t["name"] for t in await second.list_tools()] == ["cached"]
        assert len(_requests(tmp_path, "tools/list")) == 1
        assert [t["name"] for t in await second.list_tools(bypass_cache=True)] == [
            "cached"
        ]
        assert len(_requests(tmp_path, "tools/list")) == 2

    asyncio.run(exercise())
    assert len(_starts(tmp_path)) == 1


def test_list_tools_with_zero_ttl_is_not_cached(tmp_path: Path) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "tools/list": {
                "result": _tools_result([_ok_tool("fresh")], ttl_ms=0)
            }
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        await transport.list_tools()
        await transport.list_tools()

    asyncio.run(exercise())
    assert len(_requests(tmp_path, "tools/list")) == 2


def test_call_tool_input_required_is_error_without_retry(tmp_path: Path) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "tools/call": {
                "sequence": [
                    {
                        "result": {
                            "resultType": "input_required",
                            "inputRequests": {"need": {"type": "text"}},
                            "requestState": "opaque",
                        }
                    },
                    {
                        "result": _call_result(
                            isError=True,
                            content=[{"type": "text", "text": "failed"}],
                        )
                    },
                    {"error": {"code": -32602, "message": "invalid params"}},
                ]
            }
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        transport = _transport(integration)
        with pytest.raises(MCPInputRequired) as excinfo:
            await transport.call_tool("alpha", {})
        assert excinfo.value.has_input_requests is True
        assert excinfo.value.has_request_state is True
        outcome = await transport.call_tool("alpha", {})
        assert outcome.is_error is True
        assert outcome.content == ({"type": "text", "text": "failed"},)
        with pytest.raises(TransportUnavailable) as error:
            await transport.call_tool("alpha", {})
        assert error.value.code == "invalid_params"
        assert error.value.jsonrpc_code == -32602

    asyncio.run(exercise())
    assert len(_requests(tmp_path, "tools/call")) == 3


def test_close_integration_transport_and_reset_cleanup(tmp_path: Path) -> None:
    first_dir = tmp_path / "first"
    first_dir.mkdir()
    second_dir = tmp_path / "second"
    second_dir.mkdir()
    first_config = _write_config(first_dir, log=str(first_dir / "requests.jsonl"))
    second_config = _write_config(
        second_dir, log=str(second_dir / "requests.jsonl")
    )
    first = _integration(first_dir, first_config)
    second = _integration(second_dir, second_config)

    async def exercise() -> None:
        first_transport = _transport(first)
        second_transport = _transport(second)
        await first_transport.list_tools()
        await second_transport.list_tools()
        first_home = Path(str(_starts(first_dir)[0]["home"]))
        second_home = Path(str(_starts(second_dir)[0]["home"]))
        close_integration_transport(first)
        assert not first_home.exists()
        assert second_home.exists()
        await second_transport.list_tools()
        assert len(_starts(second_dir)) == 1
        reset_stdio_processes()
        assert not second_home.exists()
        assert not stdio_module._STDIO_PROCESSES
        await second_transport.list_tools()
        assert len(_starts(second_dir)) == 2

    asyncio.run(exercise())


def test_async_context_manager_closes_process(tmp_path: Path) -> None:
    config_path = _write_config(tmp_path)
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        async with _transport(integration) as transport:
            assert [t["name"] for t in await transport.list_tools()] == ["ping"]
            home = Path(str(_starts(tmp_path)[0]["home"]))
            assert home.exists()
        assert not home.exists()
        assert not stdio_module._STDIO_PROCESSES

    asyncio.run(exercise())


def test_stdio_prompt_and_resource_methods_round_trip(tmp_path: Path) -> None:
    config_path = _write_config(
        tmp_path,
        handlers={
            "prompts/list": {
                "result": {
                    "resultType": "complete",
                    "prompts": [
                        {
                            "name": "review",
                            "description": "Review code",
                            "arguments": [{"name": "code", "required": True}],
                        }
                    ],
                    "ttlMs": 0,
                    "cacheScope": "private",
                }
            },
            "resources/list": {
                "result": {
                    "resultType": "complete",
                    "resources": [
                        {
                            "uri": "contained://servers",
                            "name": "Managed servers",
                            "mimeType": "application/json",
                        }
                    ],
                    "ttlMs": 0,
                    "cacheScope": "private",
                }
            },
            "resources/templates/list": {
                "result": {
                    "resultType": "complete",
                    "resourceTemplates": [
                        {
                            "uriTemplate": "contained://servers/{name}",
                            "name": "Server detail",
                        }
                    ],
                    "ttlMs": 0,
                    "cacheScope": "private",
                }
            },
            "prompts/get": {
                "result": {
                    "resultType": "complete",
                    "messages": [
                        {
                            "role": "user",
                            "content": {"type": "text", "text": "Review"},
                        }
                    ],
                }
            },
            "resources/read": {
                "result": {
                    "resultType": "complete",
                    "contents": [
                        {
                            "uri": "contained://servers",
                            "mimeType": "application/json",
                            "text": "[\"mio\"]",
                        }
                    ],
                }
            },
        },
    )
    integration = _integration(tmp_path, config_path)

    async def exercise() -> None:
        async with _transport(integration) as transport:
            prompts = await transport.list_prompts()
            assert [prompt["name"] for prompt in prompts] == ["review"]
            resources = await transport.list_resources()
            assert [resource["uri"] for resource in resources] == [
                "contained://servers"
            ]
            templates = await transport.list_resource_templates()
            assert [template["name"] for template in templates] == [
                "Server detail"
            ]
            prompt = await transport.get_prompt("review", {"code": "print(1)"})
            assert prompt.as_dict()["messages"][0]["content"]["text"] == "Review"
            resource = await transport.read_resource("contained://servers")
            assert resource.as_dict()["contents"][0]["text"] == "[\"mio\"]"

    asyncio.run(exercise())
    prompt_request = _requests(tmp_path, "prompts/get")[-1]
    assert prompt_request["params"]["name"] == "review"
    assert prompt_request["params"]["arguments"] == {"code": "print(1)"}
    resource_request = _requests(tmp_path, "resources/read")[-1]
    assert resource_request["params"]["uri"] == "contained://servers"
