"""STDIO and Streamable HTTP entry point for bundled MCP servers."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pda_mcp.bundled.calendar import CalendarServer
from pda_mcp.bundled.clock import ClockServer
from pda_mcp.bundled.http import serve_http
from pda_mcp.bundled.server import (
    BundledServer,
    dispatch,
    is_latest_candidate,
)
from pda_mcp.protocol import (
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_PARSE_ERROR,
    MAX_STDIO_REQUEST_BYTES,
    ParsedJsonRpcMessage,
    ServerProtocolError,
    error_envelope,
    parse_jsonrpc_message,
    result_envelope,
    strict_json_loads,
)

MAX_STDIO_LINE_BYTES = MAX_STDIO_REQUEST_BYTES


def _parse_http(value: str) -> tuple[str, int]:
    host, separator, port_text = value.rpartition(":")
    if not separator or not host:
        raise ValueError("invalid_http_bind")
    port = int(port_text)
    if not 1 <= port <= 65535:
        raise ValueError("invalid_http_bind")
    return host, port


def build_server(kind: str, args: argparse.Namespace) -> BundledServer:
    if kind == "clock":
        return ClockServer(timezone=args.timezone)
    if kind == "calendar":
        return CalendarServer(timezone=args.timezone)
    if kind == "schedule":
        from pda_mcp.bundled.schedule import JsonScheduleStore, ScheduleServer

        resources = tuple(
            item.strip() for item in args.resources.split(",") if item.strip()
        )
        return ScheduleServer(
            store=JsonScheduleStore(Path(args.data_dir)),
            resources=resources,
            timezone=args.timezone,
        )
    raise ValueError("unknown_bundled_server")


def _raw_request_id(raw: object) -> int | str | None:
    if not isinstance(raw, dict):
        return None
    request_id = raw.get("id")
    if isinstance(request_id, bool) or not isinstance(request_id, (int, str)):
        return None
    return request_id


def _write_message(message: dict[str, object]) -> None:
    print(json.dumps(message, ensure_ascii=False), flush=True)


def _dispatch_stdio_request(
    server: BundledServer,
    request: ParsedJsonRpcMessage,
    *,
    initialized: bool,
    ready: bool,
) -> tuple[dict[str, object], bool]:
    method = request.method
    request_id = request.request_id
    if request_id is None:
        return (
            error_envelope(
                None, JSONRPC_INVALID_REQUEST, "invalid_request"
            ),
            initialized,
        )
    try:
        if method == "initialize":
            result = dispatch(server, request)
            return result_envelope(request_id, result), True
        if is_latest_candidate(request):
            result = dispatch(server, request)
            return result_envelope(request_id, result), initialized
        if method == "ping":
            result = dispatch(server, request)
            return result_envelope(request_id, result), initialized
        if not ready:
            return (
                error_envelope(
                    request_id,
                    JSONRPC_INVALID_REQUEST,
                    "not_initialized",
                ),
                initialized,
            )
        result = dispatch(server, request)
        return result_envelope(request_id, result), initialized
    except ServerProtocolError as exc:
        return (
            error_envelope(
                request_id,
                exc.code,
                exc.message,
                exc.data,
            ),
            initialized,
        )
    except Exception:  # noqa: BLE001 - STDIO boundary hides internal failures
        return (
            error_envelope(
                request_id,
                JSONRPC_INTERNAL_ERROR,
                "internal_error",
            ),
            initialized,
        )


def serve_stdio(server: BundledServer) -> int:
    initialized = ready = False
    stdin = sys.stdin.buffer
    while True:
        line = stdin.readline(MAX_STDIO_LINE_BYTES + 2)
        if not line:
            return 0
        body = line[:-1] if line.endswith(b"\n") else line
        if len(body) > MAX_STDIO_LINE_BYTES:
            return 1
        try:
            raw = strict_json_loads(line)
        except ValueError:
            _write_message(
                error_envelope(None, JSONRPC_PARSE_ERROR, "parse_error")
            )
            continue
        try:
            request = parse_jsonrpc_message(raw)
        except ServerProtocolError as exc:
            _write_message(
                error_envelope(
                    _raw_request_id(raw),
                    exc.code,
                    exc.message,
                    exc.data,
                )
            )
            continue
        if request.is_notification:
            if request.method == "notifications/initialized" and initialized:
                ready = True
            continue
        reply, initialized = _dispatch_stdio_request(
            server,
            request,
            initialized=initialized,
            ready=ready,
        )
        _write_message(reply)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pda-bundle-mcp")
    parser.add_argument("kind", choices=("clock", "calendar", "schedule"))
    parser.add_argument("--timezone", default="UTC")
    parser.add_argument(
        "--data-dir",
        default=str(Path(sys.prefix) / "var" / "pda-schedule"),
    )
    parser.add_argument("--resources", default="default")
    parser.add_argument(
        "--http", default=None, help="serve Streamable HTTP on HOST:PORT"
    )
    parsed = parser.parse_args(argv)
    try:
        server = build_server(parsed.kind, parsed)
        if parsed.http is not None:
            host, port = _parse_http(parsed.http)
            return serve_http(server, host, port)
        return serve_stdio(server)
    except ValueError, OSError, RuntimeError:
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
