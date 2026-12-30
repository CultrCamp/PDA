"""Streamable HTTP transport for bundled MCP servers (stdlib only)."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Collection, Mapping, MutableMapping
from http import HTTPStatus
from socketserver import ThreadingMixIn
from typing import Any
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from pda_mcp.bundled.server import BundledServer, dispatch
from pda_mcp.protocol import (
    JSONRPC_INTERNAL_ERROR,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_PARSE_ERROR,
    ServerProtocolError,
    error_envelope,
    parse_jsonrpc_message,
    result_envelope,
    strict_json_loads,
    validate_http_origin,
)

MAX_HTTP_BODY_BYTES = 1_048_576


def _normalized_headers(
    headers: Mapping[str, Any] | None,
) -> dict[str, str]:
    normalized: dict[str, str] = {}
    for key, value in (headers or {}).items():
        key_text = key.decode("latin-1") if isinstance(key, bytes) else str(key)
        value_text = (
            value.decode("latin-1") if isinstance(value, bytes) else str(value)
        )
        normalized[key_text.lower()] = value_text
    return normalized


def _raw_request_id(raw: object) -> int | str | None:
    if not isinstance(raw, dict):
        return None
    request_id = raw.get("id")
    if isinstance(request_id, bool) or not isinstance(request_id, (int, str)):
        return None
    return request_id


def handle_http_request(
    server: BundledServer,
    method: str,
    path: str,
    body: bytes,
    *,
    headers: Mapping[str, Any] | None = None,
    allowed_origins: Collection[str] = (),
) -> tuple[int, dict[str, object] | None]:
    """Handle one Streamable HTTP POST and return status plus JSON payload."""
    if method != "POST":
        return 405, {"error": "method_not_allowed"}
    if path not in {"/mcp", "/"}:
        return 404, {"error": "not_found"}
    if len(body) > MAX_HTTP_BODY_BYTES:
        return 413, {"error": "request_too_large"}
    normalized = _normalized_headers(headers)
    try:
        validate_http_origin(normalized.get("origin"), allowed_origins)
    except ServerProtocolError as exc:
        return exc.http_status, {"error": exc.message}
    try:
        raw = strict_json_loads(body)
    except ValueError:
        return 400, error_envelope(None, JSONRPC_PARSE_ERROR, "parse_error")
    try:
        request = parse_jsonrpc_message(raw)
    except ServerProtocolError as exc:
        return exc.http_status, error_envelope(
            _raw_request_id(raw),
            exc.code,
            exc.message,
            exc.data,
        )
    if request.is_notification:
        return 202, None
    request_id = request.request_id
    if request_id is None:
        return 400, error_envelope(
            None, JSONRPC_INVALID_REQUEST, "invalid_request"
        )
    try:
        result = dispatch(server, request, headers=normalized)
    except ServerProtocolError as exc:
        return exc.http_status, error_envelope(
            request_id,
            exc.code,
            exc.message,
            exc.data,
        )
    except Exception:  # noqa: BLE001 - HTTP boundary hides internal failures
        return 500, error_envelope(
            request_id,
            JSONRPC_INTERNAL_ERROR,
            "internal_error",
        )
    return 200, result_envelope(request_id, result)


def _status_line(status: int) -> str:
    try:
        phrase = HTTPStatus(status).phrase
    except ValueError:
        phrase = "ERROR"
    return f"{status} {phrase}"


class StreamableHttpApp:
    """ASGI app exposing a bundled MCP server over Streamable HTTP."""

    def __init__(
        self,
        server: BundledServer,
        allowed_origins: Collection[str] = (),
    ) -> None:
        self.server = server
        self.allowed_origins = tuple(allowed_origins)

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
        raw_headers = scope.get("headers", [])
        headers: dict[str, str] = {}
        for key, value in raw_headers:
            key_text = key.decode("latin-1") if isinstance(key, bytes) else str(key)
            value_text = (
                value.decode("latin-1")
                if isinstance(value, bytes)
                else str(value)
            )
            headers[key_text.lower()] = value_text
        if method != "POST":
            status, payload = handle_http_request(
                self.server,
                method,
                path,
                b"",
                headers=headers,
                allowed_origins=self.allowed_origins,
            )
            await self._respond(send, status, payload)
            return
        raw_length = headers.get("content-length")
        if raw_length is not None:
            try:
                if int(raw_length) > MAX_HTTP_BODY_BYTES:
                    await self._respond(
                        send, 413, {"error": "request_too_large"}
                    )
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
        status, payload = handle_http_request(
            self.server,
            method,
            path,
            bytes(body),
            headers=headers,
            allowed_origins=self.allowed_origins,
        )
        await self._respond(send, status, payload)

    @staticmethod
    async def _respond(
        send: Callable[[MutableMapping[str, Any]], Awaitable[None]],
        status: int,
        payload: Mapping[str, object] | None,
    ) -> None:
        headers: list[tuple[bytes, bytes]] = []
        if payload is None:
            data = b""
            headers.append((b"content-length", b"0"))
        else:
            data = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":")
            ).encode()
            headers.append((b"content-type", b"application/json; charset=utf-8"))
            headers.append((b"content-length", str(len(data)).encode()))
        if status == 405:
            headers.append((b"allow", b"POST"))
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": data})


def wsgi_app(
    server: BundledServer,
    allowed_origins: Collection[str] = (),
) -> Callable[..., list[bytes]]:
    def app(environ: Mapping[str, Any], start_response) -> list[bytes]:
        method = str(environ.get("REQUEST_METHOD", "GET"))
        path = str(environ.get("PATH_INFO", "/"))
        headers: dict[str, str] = {}
        for key, value in environ.items():
            if key.startswith("HTTP_"):
                headers[key[5:].replace("_", "-").lower()] = str(value)
        if "CONTENT_TYPE" in environ:
            headers["content-type"] = str(environ["CONTENT_TYPE"])
        try:
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_HTTP_BODY_BYTES:
            status, payload = 413, {"error": "request_too_large"}
        else:
            stream = environ["wsgi.input"]
            body = stream.read(length) if length else b""
            status, payload = handle_http_request(
                server,
                method,
                path,
                body,
                headers=headers,
                allowed_origins=allowed_origins,
            )
        response_headers: list[tuple[str, str]]
        if payload is None:
            data = b""
            response_headers = [("Content-Length", "0")]
        else:
            data = json.dumps(
                payload, ensure_ascii=False, separators=(",", ":")
            ).encode()
            response_headers = [
                ("Content-Type", "application/json; charset=utf-8"),
                ("Content-Length", str(len(data))),
            ]
        if status == 405:
            response_headers.append(("Allow", "POST"))
        start_response(_status_line(status), response_headers)
        return [data]

    return app


class ThreadingWSGIServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True


class _QuietHandler(WSGIRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        del format, args


def create_http_server(
    server: BundledServer,
    host: str = "127.0.0.1",
    port: int = 0,
    allowed_origins: Collection[str] = (),
) -> WSGIServer:
    """Create a standalone Streamable HTTP server for one bundled MCP server."""
    return make_server(
        host,
        port,
        wsgi_app(server, allowed_origins=allowed_origins),
        server_class=ThreadingWSGIServer,
        handler_class=_QuietHandler,
    )


def serve_http(
    server: BundledServer,
    host: str,
    port: int,
    allowed_origins: Collection[str] = (),
) -> int:
    httpd = create_http_server(
        server, host, port, allowed_origins=allowed_origins
    )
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
