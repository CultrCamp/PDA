"""STDIO and Streamable HTTP entry point for bundled MCP servers."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from pda_mcp.bundled.calendar import CalendarServer
from pda_mcp.bundled.clock import ClockServer
from pda_mcp.bundled.http import serve_http
from pda_mcp.bundled.server import BundledServer, dispatch
from pda_mcp.transports import TransportUnavailable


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


def serve_stdio(server: BundledServer) -> int:
    initialized = ready = False
    while line := sys.stdin.buffer.readline(65537):
        if len(line) > 65536:
            return 1
        try:
            request = json.loads(line)
        except ValueError:
            return 1
        if not isinstance(request, dict):
            return 1
        if "jsonrpc" not in request:
            try:
                result = dispatch(server, request)
            except TransportUnavailable, ValueError, KeyError, TypeError:
                return 1
            print(json.dumps({"result": result}, ensure_ascii=False), flush=True)
            return 0
        if request.get("jsonrpc") != "2.0":
            return 1
        method = request.get("method")
        if "id" not in request:
            if method == "notifications/initialized" and initialized:
                ready = True
            continue
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": request["id"]}
        try:
            if method == "initialize" and not initialized:
                reply["result"] = dispatch(server, request)
                initialized = True
            elif ready or method == "ping":
                reply["result"] = dispatch(server, request)
            else:
                raise TransportUnavailable("not_initialized")
        except TransportUnavailable as exc:
            reply["error"] = {"code": -32000, "message": str(exc)}
        except ValueError, KeyError, TypeError:
            reply["error"] = {"code": -32602, "message": "invalid_request"}
        print(json.dumps(reply, ensure_ascii=False), flush=True)
    return 0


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
