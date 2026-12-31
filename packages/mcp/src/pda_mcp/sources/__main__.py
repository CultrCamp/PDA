"""STDIO entry point for a single named source profile."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass, replace

from pda_mcp.protocol import (
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    MAX_STDIO_REQUEST_BYTES,
    SERVER_SUPPORTED_VERSIONS,
    ParsedJsonRpcMessage,
    ServerProfile,
    ServerProtocolError,
    call_tool_error_result,
    call_tool_result,
    discover_result,
    error_envelope,
    legacy_initialize_result,
    parse_jsonrpc_message,
    request_is_latest,
    result_envelope,
    strict_json_loads,
    tools_list_result,
    validate_latest_request,
    widgets_list_result,
)
from pda_mcp.protocol import TransportUnavailable as ProtocolTransportUnavailable
from pda_mcp.transports import TransportUnavailable

from .productivity import knowledge_results
from .profiles import load_server
from .server import SourceServer, tool_fields

PROFILE = ServerProfile(
    name="pda-source",
    version="0.1.0",
    supported_versions=SERVER_SUPPORTED_VERSIONS,
    ttl_ms=60_000,
    cache_scope="private",
)
_LATEST_ONLY_METHODS = frozenset({"server/discover"})
_SAFE_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


@dataclass
class _State:
    initialized: bool = False
    ready: bool = False


def _is_latest(request: ParsedJsonRpcMessage) -> bool:
    return (
        request_is_latest(request)
        or "_meta" in request.params
        or request.method in _LATEST_ONLY_METHODS
    )


def _extract_id(raw: object) -> int | str | None:
    if isinstance(raw, dict):
        request_id = raw.get("id")
        if isinstance(request_id, (int, str)) and not isinstance(request_id, bool):
            return request_id
    return None


def _write(message: Mapping[str, object]) -> None:
    print(json.dumps(message, ensure_ascii=False), flush=True)


def _transport_failure(
    request_id: int | str, raw_code: object
) -> dict[str, object]:
    code = raw_code if isinstance(raw_code, str) and raw_code else "source_failed"
    if code in {"tool_unavailable", "unknown_tool"}:
        return error_envelope(request_id, JSONRPC_INVALID_PARAMS, "unknown_tool")
    if code == "method_not_found":
        return error_envelope(
            request_id, JSONRPC_METHOD_NOT_FOUND, "method_not_found"
        )
    if code == "not_initialized":
        return error_envelope(
            request_id, JSONRPC_INVALID_REQUEST, "not_initialized"
        )
    if not _SAFE_CODE.fullmatch(code):
        code = "source_failed"
    return result_envelope(request_id, call_tool_error_result(code))


async def _call_tool(
    server: SourceServer, request: ParsedJsonRpcMessage
) -> dict[str, object]:
    request_id = request.request_id
    assert request_id is not None
    name = request.params.get("name")
    raw_arguments = request.params.get("arguments", {})
    if (
        not isinstance(name, str)
        or not name
        or not isinstance(raw_arguments, Mapping)
    ):
        return error_envelope(
            request_id, JSONRPC_INVALID_PARAMS, "invalid_params"
        )
    try:
        tool_fields(name)
    except ValueError:
        return error_envelope(request_id, JSONRPC_INVALID_PARAMS, "unknown_tool")
    arguments = dict(raw_arguments)
    try:
        if server.target.endpoint == "knowledge://shared":
            # The authenticated host supplies only the projected, scoped hits.
            hits = arguments.pop("_pda_hits")

            async def scoped_hits(source, target, action, fields):
                return knowledge_results(hits, target.options["collection"])

            server = replace(server, fetch=scoped_hits)
        value = await server.call_tool(name, arguments)
    except ServerProtocolError as exc:
        return error_envelope(request_id, exc.code, exc.message, exc.data)
    except TransportUnavailable as exc:
        return _transport_failure(request_id, str(exc))
    except ProtocolTransportUnavailable as exc:
        return _transport_failure(request_id, exc.code)
    except ValueError, KeyError, TypeError:
        return result_envelope(
            request_id, call_tool_error_result("invalid_arguments")
        )
    except Exception:  # noqa: BLE001 - never leak raw internal failure details.
        return error_envelope(
            request_id, JSONRPC_INTERNAL_ERROR, "internal_error"
        )
    return result_envelope(request_id, call_tool_result(value))


async def _dispatch_common(
    server: SourceServer, request: ParsedJsonRpcMessage
) -> dict[str, object]:
    request_id = request.request_id
    assert request_id is not None
    match request.method:
        case "ping":
            return result_envelope(request_id, {})
        case "tools/list":
            if "cursor" in request.params:
                return error_envelope(
                    request_id, JSONRPC_INVALID_PARAMS, "invalid_cursor"
                )
            return result_envelope(
                request_id,
                tools_list_result(await server.list_tools(), PROFILE),
            )
        case "widgets/list":
            return result_envelope(
                request_id, widgets_list_result(await server.list_widgets())
            )
        case "tools/call":
            return await _call_tool(server, request)
        case _:
            return error_envelope(
                request_id, JSONRPC_METHOD_NOT_FOUND, "method_not_found"
            )


async def _dispatch_latest(
    server: SourceServer, request: ParsedJsonRpcMessage
) -> dict[str, object]:
    request_id = request.request_id
    assert request_id is not None
    if request.method == "server/discover":
        return result_envelope(request_id, discover_result(PROFILE))
    return await _dispatch_common(server, request)


async def _handle(
    server: SourceServer,
    request: ParsedJsonRpcMessage,
    state: _State,
) -> dict[str, object] | None:
    if request.is_notification:
        if request.method == "notifications/initialized" and state.initialized:
            state.ready = True
        return None
    request_id = request.request_id
    assert request_id is not None
    if _is_latest(request):
        try:
            validate_latest_request(
                request, supported_versions=PROFILE.supported_versions
            )
        except ServerProtocolError as exc:
            return error_envelope(
                request_id, exc.code, exc.message, exc.data
            )
        return await _dispatch_latest(server, request)
    if request.method == "initialize" and not state.initialized:
        state.initialized = True
        requested = request.params.get("protocolVersion")
        return result_envelope(
            request_id,
            legacy_initialize_result(
                PROFILE, requested if isinstance(requested, str) else None
            ),
        )
    if not state.ready and request.method != "ping":
        return error_envelope(
            request_id, JSONRPC_INVALID_REQUEST, "not_initialized"
        )
    return await _dispatch_common(server, request)


async def serve(name: str) -> int:
    server = load_server(name)
    state = _State()
    while line := sys.stdin.buffer.readline(MAX_STDIO_REQUEST_BYTES + 2):
        body = line[:-1] if line.endswith(b"\n") else line
        if len(body) > MAX_STDIO_REQUEST_BYTES:
            return 1
        try:
            raw = strict_json_loads(line)
        except ValueError, RecursionError:
            _write(error_envelope(None, JSONRPC_PARSE_ERROR, "parse_error"))
            continue
        try:
            request = parse_jsonrpc_message(raw)
        except ServerProtocolError as exc:
            _write(
                error_envelope(
                    _extract_id(raw), exc.code, exc.message
                )
            )
            continue
        try:
            reply = await _handle(server, request, state)
        except Exception:  # noqa: BLE001 - keep the persistent loop alive.
            if request.is_notification:
                continue
            reply = error_envelope(
                request.request_id,
                JSONRPC_INTERNAL_ERROR,
                "internal_error",
            )
        if reply is not None:
            _write(reply)
    return 0


def main() -> int:
    if len(sys.argv) != 2:
        return 1
    try:
        return asyncio.run(serve(sys.argv[1]))
    except KeyError, ValueError, RuntimeError, TypeError, OSError, AttributeError:
        # STDIO is protocol-only. Raw configuration or service errors may contain secrets.
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
