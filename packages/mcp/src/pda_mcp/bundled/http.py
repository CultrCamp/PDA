"""Streamable HTTP transport for bundled MCP servers (stdlib only)."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Mapping, MutableMapping
from socketserver import ThreadingMixIn
from typing import Any
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from pda_mcp.bundled.server import BundledServer, dispatch
from pda_mcp.transports import TransportUnavailable

MAX_HTTP_BODY_BYTES = 1_048_576


def _json_rpc(
    server: BundledServer, request: Mapping[str, Any]
) -> tuple[int, dict[str, object]]:
    if "id" not in request:
        return 202, {}
    reply: dict[str, object] = {"jsonrpc": "2.0", "id": request["id"]}
    try:
        reply["result"] = dispatch(server, request)
    except TransportUnavailable as exc:
        reply["error"] = {"code": -32000, "message": str(exc)}
    except ValueError, KeyError, TypeError:
        reply["error"] = {"code": -32602, "message": "invalid_request"}
    return 200, reply


def handle_http_request(
    server: BundledServer, method: str, path: str, body: bytes
) -> tuple[int, dict[str, object]]:
    """Handle one Streamable HTTP POST for either JSON-RPC or the PDA client frame."""
    if method != "POST":
        return 405, {"error": "method_not_allowed"}
    if path.rstrip("/") not in {"/mcp", ""}:
        return 404, {"error": "not_found"}
    if len(body) > MAX_HTTP_BODY_BYTES:
        return 413, {"error": "request_too_large"}
    try:
        parsed = json.loads(body)
    except ValueError:
        return 400, {"error": "invalid_request"}
    if not isinstance(parsed, dict):
        return 400, {"error": "invalid_request"}
    if "jsonrpc" in parsed:
        if parsed.get("jsonrpc") != "2.0":
            return 400, {"error": "invalid_request"}
        return _json_rpc(server, parsed)
    try:
        result = dispatch(server, parsed)
    except TransportUnavailable as exc:
        return 400, {"error": str(exc)}
    except ValueError, KeyError, TypeError:
        return 400, {"error": "invalid_request"}
    if parsed.get("method") == "tools/call":
        return 200, {"result": result}
    return 200, result


class StreamableHttpApp:
    """ASGI app exposing a bundled MCP server over Streamable HTTP."""

    def __init__(self, server: BundledServer) -> None:
        self.server = server

    async def __call__(
        self,
        scope: MutableMapping[str, Any],
        receive: Callable[[], Awaitable[MutableMapping[str, Any]]],
        send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
    ) -> None:
        if scope.get("type") != "http":
            raise ValueError("http_only")
        method = str(scope.get("method", "GET"))
        path = str(scope.get("path", "/"))
        if method != "POST":
            status, payload = handle_http_request(self.server, method, path, b"")
            await self._respond(send, status, payload)
            return
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        raw_length = headers.get(b"content-length")
        if raw_length is not None:
            try:
                if int(raw_length) > MAX_HTTP_BODY_BYTES:
                    await self._respond(send, 413, {"error": "request_too_large"})
                    return
            except ValueError:
                pass
        body = bytearray()
        while True:
            message = await receive()
            chunk = message.get("body", b"")
            body.extend(chunk)
            if len(body) > MAX_HTTP_BODY_BYTES:
                await self._respond(send, 413, {"error": "request_too_large"})
                return
            if not message.get("more_body", False):
                break
        status, payload = handle_http_request(self.server, method, path, bytes(body))
        await self._respond(send, status, payload)

    @staticmethod
    async def _respond(send, status: int, payload: Mapping[str, object]) -> None:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(data)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": data})


def wsgi_app(server: BundledServer) -> Callable[..., list[bytes]]:
    def app(environ: Mapping[str, Any], start_response) -> list[bytes]:
        method = str(environ.get("REQUEST_METHOD", "GET"))
        path = str(environ.get("PATH_INFO", "/"))
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_HTTP_BODY_BYTES:
            status, payload = 413, {"error": "request_too_large"}
        else:
            stream = environ["wsgi.input"]
            body = stream.read(length) if length else b""
            status, payload = handle_http_request(server, method, path, body)
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        start_response(
            f"{status} {'OK' if status < 400 else 'ERROR'}",
            [
                ("Content-Type", "application/json; charset=utf-8"),
                ("Content-Length", str(len(data))),
            ],
        )
        return [data]

    return app


class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        del format, args


def create_http_server(
    server: BundledServer, host: str = "127.0.0.1", port: int = 0
) -> WSGIServer:
    """Create a standalone Streamable HTTP server for one bundled MCP server."""
    return make_server(
        host,
        port,
        wsgi_app(server),
        server_class=ThreadingWSGIServer,
        handler_class=_QuietHandler,
    )


def serve_http(server: BundledServer, host: str, port: int) -> int:
    httpd = create_http_server(server, host, port)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        return 0
    finally:
        httpd.server_close()
    return 0


__all__ = [
    "MAX_HTTP_BODY_BYTES",
    "StreamableHttpApp",
    "create_http_server",
    "handle_http_request",
    "serve_http",
    "wsgi_app",
]
