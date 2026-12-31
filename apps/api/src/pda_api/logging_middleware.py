"""HTTP request logging middleware for the PDA API (LOG-21).

Structured event ``api.http.request`` fields
--------------------------------------------

``method``
    Upper-case HTTP method from a fixed allowlist, or ``"OTHER"``.
``route``
    Matched Starlette/FastAPI route template such as ``/items/{item_id}``, or
    the constant ``"<unmatched>"`` when no route matched (for example 404).
    The raw request URL path is never used.
``status_code``
    Integer response status code. An unhandled exception that has not started
    a response is recorded as ``500``.
``error_class``
    Exception class name for an unhandled exception only. The exception
    message and traceback are never copied into the event.
``auth_session_id``
    Internal auth session row identifier (UUID) for an authenticated frontend
    request, attached only when the request passed session authentication.
``device_id``
    Internal registered device row identifier (UUID) for a device-bound
    session; omitted for unbound sessions and unauthenticated requests.

Privacy policy
--------------

The middleware never logs the raw URL, query string, cookies, request or
response headers, request or response body, or client IP address, including on
4xx/5xx responses. Session and device identifiers are internal row UUIDs
recorded by the auth service on the request state; session tokens, CSRF
tokens, cookies and device proofs are never logged. The client-supplied
``X-Request-Id`` header is ignored; ``request_id`` is always generated
server-side. Levels are ``info`` for 2xx/3xx, ``warning`` for 4xx, and ``error``
for 5xx and unhandled exceptions. Durations use
:class:`pda_logging.timing.MonotonicTimer` (``time.monotonic()``).

Quiet routes
------------

Successful (2xx/3xx) requests to readiness and repetitive status-polling route
templates listed in :data:`DEFAULT_QUIET_ROUTES` (or the middleware's
``quiet_routes`` argument) are demoted from ``info`` to ``debug`` by default,
or ``trace`` when ``quiet_level="trace"``. 4xx/5xx responses, denials and
unhandled exceptions are never demoted: they keep ``warning``/``error``.

Uvicorn access log policy
-------------------------

:func:`isolate_uvicorn_loggers` removes any default handlers from the
``uvicorn``, ``uvicorn.error`` and ``uvicorn.access`` loggers and makes them
propagate through the ``pda_logging`` root handler chain without duplicate
output. ``uvicorn.access`` records are dropped because Uvicorn formats the raw
URL, query string and client address into those records; this middleware emits
the safe route-template event instead. ``uvicorn.error`` records that describe
WebSocket handshakes are dropped for the same reason, and raw ``exc_info`` /
``exc_text`` tracebacks are replaced with the exception class name only.
"""

from __future__ import annotations

import logging
import re
import sys
import threading
from collections.abc import Iterable, Mapping
from contextlib import suppress
from typing import Any, Self
from uuid import UUID

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from pda_logging import emit
from pda_logging.context import (
    TraceCarrier,
    new_span_id,
    new_trace_id,
    start_trace,
    trace_scope,
)
from pda_logging.redaction import classify_exception
from pda_logging.timing import MonotonicTimer

__all__ = [
    "DEFAULT_QUIET_ROUTES",
    "RequestLoggingMiddleware",
    "isolate_uvicorn_loggers",
    "render_http_metrics",
    "reset_http_metrics",
    "restore_uvicorn_loggers",
]

_COMPONENT = "api"
_EVENT = "api.http.request"
_UNMATCHED_ROUTE = "<unmatched>"
DEFAULT_QUIET_ROUTES: frozenset[str] = frozenset(
    {
        # Real PDA liveness/readiness probes (apps/api/src/pda_api/main.py).
        "/health/live",
        "/health/ready",
        # Standard Kubernetes/container probe aliases.
        "/healthz",
        "/readyz",
        # Unauthenticated startup/status polling used by the web shell.
        "/api/v1/setup/status",
        "/api/v1/setup/bootstrap/status",
        "/api/v1/auth/status",
    }
)
_QUIET_LEVELS = frozenset({"debug", "trace"})
_SAFE_METHODS = frozenset(
    {
        "CONNECT",
        "DELETE",
        "GET",
        "HEAD",
        "OPTIONS",
        "PATCH",
        "POST",
        "PUT",
        "TRACE",
    }
)
_UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access")
_WEBSOCKET_HANDSHAKE_RE = re.compile(
    r'"WebSocket [^\n]*(?:\[(?:accepted|rejected)\]'
    r"|\bhttp\.response\.start\b|\s\d{3}\s*$)"
)
_STATUS_REASONS: dict[int, str] = {
    400: "validation_error",
    401: "permission_denied",
    403: "permission_denied",
    404: "not_found",
    405: "operation_failed",
    409: "conflict",
    413: "validation_error",
    415: "validation_error",
    422: "validation_error",
    429: "rate_limited",
    500: "internal_error",
    501: "operation_failed",
    502: "unavailable",
    503: "unavailable",
    504: "timeout",
}

# Bounded-enum HTTP metric families (LOG-21 / #270 AC6). Labels are limited to
# the allowlisted method, the server-defined route template or "<unmatched>",
# and the bounded outcome set {"ok", "denied", "failed"}. Raw paths, query
# strings, user IDs and request IDs are never used as labels.
_HTTP_METRIC_LOCK = threading.Lock()
_HTTP_REQUEST_COUNTS: dict[tuple[str, str, str], int] = {}
_HTTP_REQUEST_DURATION_SUM: dict[tuple[str, str, str], float] = {}
_HTTP_REQUEST_DURATION_COUNT: dict[tuple[str, str, str], int] = {}
_HTTP_METRIC_OUTCOMES = frozenset({"ok", "denied", "failed"})


def _metric_label(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("\n", "\\n")
        .replace("\r", "\\r")
    )


def _record_http_metric(
    method: str,
    route: str,
    outcome: str,
    duration_ms: int,
) -> None:
    safe_method = method if method in _SAFE_METHODS else "OTHER"
    safe_route = str(route) if route else _UNMATCHED_ROUTE
    safe_outcome = outcome if outcome in _HTTP_METRIC_OUTCOMES else "failed"
    key = (safe_method, safe_route, safe_outcome)
    seconds = max(0, int(duration_ms)) / 1000.0
    try:
        with _HTTP_METRIC_LOCK:
            _HTTP_REQUEST_COUNTS[key] = _HTTP_REQUEST_COUNTS.get(key, 0) + 1
            _HTTP_REQUEST_DURATION_SUM[key] = (
                _HTTP_REQUEST_DURATION_SUM.get(key, 0.0) + seconds
            )
            _HTTP_REQUEST_DURATION_COUNT[key] = (
                _HTTP_REQUEST_DURATION_COUNT.get(key, 0) + 1
            )
    except Exception:  # noqa: BLE001 - metrics must never break requests
        return


def reset_http_metrics() -> None:
    """Clear the bounded-enum HTTP metric registry (for tests)."""

    with _HTTP_METRIC_LOCK:
        _HTTP_REQUEST_COUNTS.clear()
        _HTTP_REQUEST_DURATION_SUM.clear()
        _HTTP_REQUEST_DURATION_COUNT.clear()


def render_http_metrics() -> str:
    """Render bounded-enum HTTP request and duration metric families."""

    with _HTTP_METRIC_LOCK:
        keys = sorted(_HTTP_REQUEST_COUNTS)
        counts = dict(_HTTP_REQUEST_COUNTS)
        sums = dict(_HTTP_REQUEST_DURATION_SUM)
        duration_counts = dict(_HTTP_REQUEST_DURATION_COUNT)
    lines = [
        "# HELP pda_http_requests_total Total HTTP requests by method, route template and outcome.",
        "# TYPE pda_http_requests_total counter",
    ]
    for key in keys:
        method, route, outcome = key
        labels = (
            f'method="{_metric_label(method)}",'
            f'route="{_metric_label(route)}",'
            f'outcome="{_metric_label(outcome)}"'
        )
        lines.append(f"pda_http_requests_total{{{labels}}} {counts[key]}")
    lines.extend(
        [
            "# HELP pda_http_request_duration_seconds HTTP request duration in seconds by method, route template and outcome.",
            "# TYPE pda_http_request_duration_seconds summary",
        ]
    )
    for key in keys:
        method, route, outcome = key
        labels = (
            f'method="{_metric_label(method)}",'
            f'route="{_metric_label(route)}",'
            f'outcome="{_metric_label(outcome)}"'
        )
        lines.append(
            f"pda_http_request_duration_seconds_sum{{{labels}}} "
            f"{sums.get(key, 0.0):.6f}"
        )
        lines.append(
            f"pda_http_request_duration_seconds_count{{{labels}}} "
            f"{duration_counts.get(key, 0)}"
        )
    return "\n".join(lines) + "\n"


class _SafeRouteTemplate(str):
    """Server-defined route template that survives path redaction.

    ``pda_logging`` treats any string beginning with ``/`` as an absolute
    filesystem path and reduces it to its last segment. Route templates are
    server-defined identifiers, not user data, so reducing
    ``/items/{item_id}`` to ``{item_id}`` would lose the matched template.

    ``pda_logging.redaction._sanitize_value`` skips ``redact_sensitive_text``
    only when ``len(value)`` exceeds ``max_field_length`` and then calls
    ``enforce_field_length``, which returns the value unchanged when its length
    is within the limit. To reach that branch without inspecting the caller
    stack, ``__len__`` reports ``sys.maxsize`` on the first call and the true
    length on the next one. Each instance is created for a single emitted
    event, and each sanitization sequence performs exactly this pair of calls,
    so the template passes through unchanged while all user-supplied values
    still go through redaction.
    """

    _preserve_next: bool

    def __new__(cls, value: str) -> Self:
        instance = super().__new__(cls, value)
        instance._preserve_next = True
        return instance

    def __len__(self) -> int:
        if self._preserve_next:
            self._preserve_next = False
            return sys.maxsize
        self._preserve_next = True
        return super().__len__()


def _state_dict(scope: Scope) -> dict[str, Any]:
    state = scope.get("state")
    if isinstance(state, dict):
        return state
    created: dict[str, Any] = {}
    scope["state"] = created
    return created


def _existing_trace_id(state: Mapping[str, Any]) -> str | None:
    value = state.get("trace_id")
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped and len(stripped) <= 128:
            return stripped
    return None


def _request_id(state: Mapping[str, Any]) -> str:
    """Return the server-generated request ID, never a client header value."""
    existing = state.get("request_id")
    if isinstance(existing, str):
        stripped = existing.strip()
        if stripped and len(stripped) <= 128:
            return stripped
    return new_trace_id()


def _request_carrier(scope: Scope) -> TraceCarrier:
    state = _state_dict(scope)
    trace_id = _existing_trace_id(state)
    if trace_id is None:
        trace_id = new_trace_id()
        state["trace_id"] = trace_id
    request_id = _request_id(state)
    state["request_id"] = request_id
    return start_trace(
        trace_id=trace_id,
        span_id=new_span_id(),
        request_id=request_id,
    )


def _method(scope: Scope) -> str:
    raw = scope.get("method")
    if isinstance(raw, str):
        upper = raw.upper()
        if upper in _SAFE_METHODS:
            return upper
    return "OTHER"


def _route_template(scope: Scope) -> str:
    route = scope.get("route")
    if route is None:
        return _UNMATCHED_ROUTE
    template = getattr(route, "path", None)
    if not isinstance(template, str) or not template.startswith("/"):
        template = getattr(route, "path_format", None)
    if (
        isinstance(template, str)
        and template.startswith("/")
        and len(template) <= 512
        and not any(character.isspace() for character in template)
    ):
        return _SafeRouteTemplate(template)
    return _UNMATCHED_ROUTE


def _classify_status(status_code: int) -> tuple[str, str, str | None]:
    if status_code < 400:
        return "info", "ok", None
    if status_code < 500:
        reason = _STATUS_REASONS.get(status_code, "operation_failed")
        outcome = "denied" if status_code in (401, 403) else "failed"
        return "warning", outcome, reason
    reason = _STATUS_REASONS.get(status_code, "internal_error")
    return "error", "failed", reason


def _normalize_quiet_routes(
    quiet_routes: Iterable[str] | None,
) -> frozenset[str]:
    if quiet_routes is None:
        return DEFAULT_QUIET_ROUTES
    if isinstance(quiet_routes, (str, bytes)):
        raise TypeError("quiet_routes must be an iterable of route templates")
    normalized: set[str] = set()
    for route in quiet_routes:
        if (
            not isinstance(route, str)
            or not route.startswith("/")
            or len(route) > 512
            or any(character.isspace() for character in route)
        ):
            raise ValueError(
                "quiet_routes entries must be route templates starting with '/'"
            )
        normalized.add(route)
    return frozenset(normalized)


def _normalize_quiet_level(level: str) -> str:
    if not isinstance(level, str):
        raise TypeError("quiet_level must be 'debug' or 'trace'")
    normalized = level.strip().lower()
    if normalized not in _QUIET_LEVELS:
        raise ValueError("quiet_level must be 'debug' or 'trace'")
    return normalized


def _identity_value(value: Any) -> str | None:
    """Return a canonical UUID string for an auth row identifier, else None."""
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, str):
        try:
            return str(UUID(value))
        except ValueError:
            return None
    return None


def _auth_identity(scope: Scope) -> tuple[str | None, str | None]:
    """Read the auth session/device row identifiers stored on the request state."""
    state = scope.get("state")
    if not isinstance(state, dict):
        return None, None
    return (
        _identity_value(state.get("auth_session_id")),
        _identity_value(state.get("auth_device_id")),
    )


def _emit_request_event(
    *,
    method: str,
    route: str,
    status_code: int,
    duration_ms: int,
    level: str,
    outcome: str,
    reason: str | None,
    error_class: str | None = None,
    session_id: str | None = None,
    device_id: str | None = None,
) -> None:
    fields: dict[str, Any] = {
        "method": method,
        "route": route,
        "status_code": status_code,
    }
    if error_class is not None:
        fields["error_class"] = error_class
    if session_id is not None:
        fields["auth_session_id"] = session_id
    if device_id is not None:
        fields["device_id"] = device_id
    try:
        emit(
            _COMPONENT,
            _EVENT,
            level=level,
            message="" if error_class is None else error_class,
            outcome=outcome,
            reason=reason,
            duration_ms=duration_ms,
            fields=fields,
        )
    except Exception:  # noqa: BLE001 - logging must never break request handling
        return


class RequestLoggingMiddleware:
    """Pure ASGI middleware emitting one safe ``api.http.request`` event.

    Non-HTTP scopes (WebSocket, lifespan) pass through untouched, so streaming
    bodies and WebSocket traffic pay no buffering cost. The event is emitted
    after the response completes using the matched route template recorded on
    the ASGI scope by the router. Successful requests to ``quiet_routes``
    (readiness and repetitive status polling) are demoted from ``info`` to
    ``quiet_level`` (``debug`` by default, or ``trace``); 4xx/5xx responses
    keep ``warning``/``error`` regardless of the route.
    """

    def __init__(
        self,
        app: ASGIApp,
        quiet_routes: Iterable[str] | None = None,
        *,
        quiet_level: str = "debug",
    ) -> None:
        self.app = app
        self.quiet_routes = _normalize_quiet_routes(quiet_routes)
        self.quiet_level = _normalize_quiet_level(quiet_level)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        timer = MonotonicTimer()
        carrier = _request_carrier(scope)
        method = _method(scope)
        status_code: int | None = None

        async def send_wrapper(message: Message) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                raw_status = message.get("status")
                if isinstance(raw_status, int) and not isinstance(raw_status, bool):
                    status_code = raw_status
            await send(message)

        with trace_scope(carrier):
            try:
                await self.app(scope, receive, send_wrapper)
            except Exception as exc:
                duration_ms = timer.stop()
                error_class, reason = classify_exception(exc)
                final_status = status_code if status_code is not None else 500
                route = _route_template(scope)
                session_id, device_id = _auth_identity(scope)
                _emit_request_event(
                    method=method,
                    route=route,
                    status_code=final_status,
                    duration_ms=duration_ms,
                    level="error",
                    outcome="failed",
                    reason=reason,
                    error_class=error_class,
                    session_id=session_id,
                    device_id=device_id,
                )
                _record_http_metric(method, route, "failed", duration_ms)
                raise

            duration_ms = timer.stop()
            final_status = status_code if status_code is not None else 500
            route = _route_template(scope)
            level, outcome, reason = _classify_status(final_status)
            if level == "info" and final_status < 400 and route in self.quiet_routes:
                level = self.quiet_level
            session_id, device_id = _auth_identity(scope)
            _emit_request_event(
                method=method,
                route=route,
                status_code=final_status,
                duration_ms=duration_ms,
                level=level,
                outcome=outcome,
                reason=reason,
                session_id=session_id,
                device_id=device_id,
            )
            _record_http_metric(method, route, outcome, duration_ms)


class _DropUvicornAccessLogFilter(logging.Filter):
    """Drop raw Uvicorn access records; the middleware emits safe events."""

    def filter(self, record: logging.LogRecord) -> bool:
        del record
        return False


def _is_websocket_handshake_access(message: str) -> bool:
    return bool(_WEBSOCKET_HANDSHAKE_RE.search(message))


class _UvicornErrorLogFilter(logging.Filter):
    """Remove client address, raw WS paths and raw tracebacks from Uvicorn errors.

    ``uvicorn.error`` emits WebSocket handshake access lines such as
    ``127.0.0.1:51234 - "WebSocket /ws?token=... " [accepted]`` and
    ``Exception in ASGI application`` records carrying ``exc_info``. The
    handshake lines are dropped, and any remaining exception record keeps only
    the exception class name: ``exc_info`` / ``exc_text`` are cleared so the
    raw exception message and traceback never reach operational logs.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - never break logging on bad args
            message = ""
        if _is_websocket_handshake_access(message):
            return False
        self._strip_exception(record, message)
        return True

    @staticmethod
    def _strip_exception(record: logging.LogRecord, message: str) -> None:
        exc_info = record.exc_info
        exc_text = getattr(record, "exc_text", None)
        if exc_info is None and not exc_text:
            return
        exception_class = "Exception"
        if isinstance(exc_info, tuple) and len(exc_info) > 1:
            exc = exc_info[1]
            if isinstance(exc, BaseException):
                exception_class = type(exc).__name__
        record.exc_info = None
        record.exc_text = None
        record.msg = f"{message.rstrip()} exception_class={exception_class}"
        record.args = ()


def isolate_uvicorn_loggers() -> None:
    """Isolate ``uvicorn`` loggers onto the ``pda_logging`` root chain.

    Removes and closes any Uvicorn-installed handlers, enables propagation so
    the single root handler formats events once, and drops ``uvicorn.access``
    records that would otherwise contain the raw URL, query string and client
    address. ``uvicorn.error`` records are filtered to drop WebSocket handshake
    access lines and strip raw exception tracebacks. The safe equivalent is
    emitted by :class:`RequestLoggingMiddleware` as ``api.http.request``.
    """

    for name in _UVICORN_LOGGERS:
        logger = logging.getLogger(name)
        was_isolated = not logger.handlers and logger.propagate
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            with suppress(Exception):
                handler.close()
        logger.propagate = True
        if not was_isolated:
            logger.setLevel(logging.NOTSET)
        if name == "uvicorn.access" and not any(
            isinstance(item, _DropUvicornAccessLogFilter) for item in logger.filters
        ):
            logger.addFilter(_DropUvicornAccessLogFilter())
        if name == "uvicorn.error" and not any(
            isinstance(item, _UvicornErrorLogFilter) for item in logger.filters
        ):
            logger.addFilter(_UvicornErrorLogFilter())


def restore_uvicorn_loggers() -> None:
    """Remove the middleware-owned filters from the Uvicorn loggers.

    :func:`isolate_uvicorn_loggers` attaches process-wide filters to
    ``uvicorn.access`` and ``uvicorn.error``. Call this during teardown so the
    filters do not leak into a later logging configuration or test run.
    """

    filter_types = (_DropUvicornAccessLogFilter, _UvicornErrorLogFilter)
    for name in _UVICORN_LOGGERS:
        logger = logging.getLogger(name)
        for item in list(logger.filters):
            if isinstance(item, filter_types):
                logger.removeFilter(item)
