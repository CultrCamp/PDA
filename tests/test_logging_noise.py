"""Tests for logging noise suppression (LOG-24)."""

from __future__ import annotations

import asyncio
import io
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from pda_api.auth import utc_now
from pda_api.logging_middleware import (
    DEFAULT_QUIET_ROUTES,
    RequestLoggingMiddleware,
    isolate_uvicorn_loggers,
    restore_uvicorn_loggers,
)
from pda_api.server import create_server_app
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace
from pda_logging.runtime import TRACE_LEVEL_NUM, WebSocketKeepaliveFilter
from pda_logging.testing import MemoryCaptureSink
from pda_persistence.auth_store import MemoryNormalizedAuthStore
from pda_persistence.chat import WorkerHealth
from pda_persistence.env_config import ServerEnvConfig

QUIET_PATHS = (
    "/health/live",
    "/health/ready",
    "/healthz",
    "/readyz",
    "/api/v1/setup/status",
    "/api/v1/setup/bootstrap/status",
    "/api/v1/auth/status",
)
NON_QUIET_PATHS = (
    "/api/v1/items",
    "/api/v1/runtime",
    "/api/v1/ops/diagnostics",
)


@pytest.fixture(autouse=True)
def _isolated_logging() -> Iterator[None]:
    clear_trace()
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)
    restore_uvicorn_loggers()
    clear_trace()


def _make_noise_app(**middleware_kwargs: Any) -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware, **middleware_kwargs)

    async def status(request: Request) -> JSONResponse:
        code = int(request.query_params.get("status", "200"))
        return JSONResponse(status_code=code, content={"status": code})

    for path in (*QUIET_PATHS, *NON_QUIET_PATHS):
        app.add_api_route(path, status, methods=["GET"])
    return app


def test_default_quiet_routes_cover_real_probes_and_exclude_on_demand_endpoints() -> (
    None
):
    assert DEFAULT_QUIET_ROUTES == frozenset(QUIET_PATHS)
    assert "/api/v1/runtime" not in DEFAULT_QUIET_ROUTES
    assert "/api/v1/ops/diagnostics" not in DEFAULT_QUIET_ROUTES
    assert "/live" not in DEFAULT_QUIET_ROUTES
    assert "/api/v1/status" not in DEFAULT_QUIET_ROUTES


def test_websocket_keepalive_and_ping_pong_logs_are_demoted_to_trace() -> None:
    stream = io.StringIO()
    sink = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(level="info", stream=stream, extra_sinks=(sink,))
    )
    logger = logging.getLogger("uvicorn.error")
    logger.setLevel(logging.DEBUG)

    logger.info("uvicorn-info-marker")
    logger.info('> TEXT \'{"type":"keepalive"}\' [22 bytes]')
    logger.debug("> PING '' [0 bytes]")
    logger.info("% sent keepalive ping")
    logger.debug("< PONG '' [4 bytes]")

    output = stream.getvalue()
    assert output.count("uvicorn-info-marker") == 1
    assert "keepalive" not in output
    assert "PING" not in output
    assert "PONG" not in output
    events = sink.find(component="uvicorn")
    assert len(events) == 1
    assert events[0].message == "uvicorn-info-marker"

    stream.seek(0)
    stream.truncate(0)
    sink.clear()
    logger.setLevel(TRACE_LEVEL_NUM)
    logger.info('> TEXT \'{"type":"keepalive"}\' [22 bytes]')
    logger.debug("> PING '' [0 bytes]")
    logger.debug("< PONG '' [4 bytes]")

    trace_events = sink.find(component="uvicorn", level="trace")
    assert len(trace_events) == 3
    assert all(event.level.value == "trace" for event in trace_events)
    trace_output = stream.getvalue()
    assert "keepalive" in trace_output
    assert "> PING" in trace_output
    assert "< PONG" in trace_output
    assert trace_output.count("TRACE") == 3


def test_shutdown_logging_removes_websocket_keepalive_filter() -> None:
    configure_logging(LoggingRuntimeConfig(level="info"))
    uvicorn_error = logging.getLogger("uvicorn.error")
    assert any(
        isinstance(item, WebSocketKeepaliveFilter) for item in uvicorn_error.filters
    )

    shutdown_logging(timeout=2.0)

    assert not any(
        isinstance(item, WebSocketKeepaliveFilter) for item in uvicorn_error.filters
    )


def test_aiosqlite_info_and_debug_are_suppressed_while_warning_and_error_pass() -> None:
    stream = io.StringIO()
    sink = MemoryCaptureSink()
    runtime = configure_logging(
        LoggingRuntimeConfig(level="debug", stream=stream, extra_sinks=(sink,))
    )
    logger = logging.getLogger("aiosqlite")
    assert logger.level == logging.WARNING
    assert runtime.is_enabled("aiosqlite", "debug") is False
    assert runtime.is_enabled("aiosqlite", "info") is False
    assert runtime.is_enabled("aiosqlite", "warning") is True

    logger.debug("aiosqlite-debug-marker")
    logger.info("aiosqlite-info-marker")
    logging.getLogger("aiosqlite.core").info("aiosqlite-child-info-marker")
    logger.warning("aiosqlite-warning-marker")
    logger.error("aiosqlite-error-marker")

    output = stream.getvalue()
    assert "aiosqlite-debug-marker" not in output
    assert "aiosqlite-info-marker" not in output
    assert "aiosqlite-child-info-marker" not in output
    assert output.count("aiosqlite-warning-marker") == 1
    assert output.count("aiosqlite-error-marker") == 1
    events = sink.find(component="aiosqlite")
    assert [event.level.value for event in events] == ["warning", "error"]


def test_successful_readiness_and_polling_requests_demoted_to_debug() -> None:
    stream = io.StringIO()
    sink = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(level="debug", stream=stream, extra_sinks=(sink,))
    )
    app = _make_noise_app()

    with TestClient(app) as client:
        for path in QUIET_PATHS:
            assert client.get(path).status_code == 200
        for path in NON_QUIET_PATHS:
            assert client.get(path).status_code == 200

    events = sink.find(event="api.http.request")
    quiet_events = [
        event for event in events if event.fields["route"] in QUIET_PATHS
    ]
    assert len(quiet_events) == len(QUIET_PATHS)
    assert all(event.level.value == "debug" for event in quiet_events)
    assert all(event.outcome == "ok" for event in quiet_events)
    normal_events = [
        event for event in events if event.fields["route"] in NON_QUIET_PATHS
    ]
    assert len(normal_events) == len(NON_QUIET_PATHS)
    assert all(event.level.value == "info" for event in normal_events)


def test_successful_quiet_requests_absent_at_info_while_failures_stay_warning_or_error() -> (
    None
):
    stream = io.StringIO()
    sink = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(level="info", stream=stream, extra_sinks=(sink,))
    )
    app = _make_noise_app()

    with TestClient(app) as client:
        for path in QUIET_PATHS:
            assert client.get(path).status_code == 200
        assert client.get("/api/v1/items").status_code == 200
        assert client.get("/api/v1/runtime").status_code == 200
        assert client.get("/health/ready?status=503").status_code == 503
        assert client.get("/health/live?status=500").status_code == 500
        assert client.get("/api/v1/auth/status?status=403").status_code == 403
        assert client.get("/api/v1/setup/status?status=429").status_code == 429

    events = sink.find(event="api.http.request")
    assert len(events) == 6
    success_events = [
        event for event in events if event.fields["status_code"] < 400
    ]
    assert {event.fields["route"] for event in success_events} == {
        "/api/v1/items",
        "/api/v1/runtime",
    }
    assert all(event.level.value == "info" for event in success_events)
    failure_levels = {
        (event.fields["route"], event.fields["status_code"]): event.level.value
        for event in events
        if event.fields["status_code"] >= 400
    }
    assert failure_levels == {
        ("/health/ready", 503): "error",
        ("/health/live", 500): "error",
        ("/api/v1/auth/status", 403): "warning",
        ("/api/v1/setup/status", 429): "warning",
    }


def test_configurable_quiet_routes_and_trace_level() -> None:
    stream = io.StringIO()
    sink = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(level="trace", stream=stream, extra_sinks=(sink,))
    )
    app = FastAPI()
    app.add_middleware(
        RequestLoggingMiddleware,
        quiet_routes={"/api/v1/custom-poll"},
        quiet_level="trace",
    )

    async def status() -> dict[str, str]:
        return {"status": "ok"}

    app.add_api_route("/api/v1/custom-poll", status, methods=["GET"])
    app.add_api_route("/healthz", status, methods=["GET"])

    with TestClient(app) as client:
        assert client.get("/api/v1/custom-poll").status_code == 200
        assert client.get("/healthz").status_code == 200

    events = sink.find(event="api.http.request")
    custom = [
        event
        for event in events
        if event.fields["route"] == "/api/v1/custom-poll"
    ]
    health = [event for event in events if event.fields["route"] == "/healthz"]
    assert len(custom) == 1
    assert custom[0].level.value == "trace"
    assert len(health) == 1
    assert health[0].level.value == "info"


class _ReadyDiagnostics:
    async def worker_health(self) -> WorkerHealth:
        return WorkerHealth(status="ready", heartbeat_age_seconds=1.0)


def _make_server_app() -> FastAPI:
    config = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_database": "pda",
            "postgres_username": "owner",
            "auth_mode": "disabled",
        }
    )
    app = create_server_app(config, config_path=Path("config.yaml"))
    auth_store = MemoryNormalizedAuthStore()
    asyncio.run(auth_store.seed_owner(uuid4(), now=utc_now()))
    app.state.auth.store = auth_store
    app.state.diagnostics = _ReadyDiagnostics()
    return app


async def _request_server(app: FastAPI) -> dict[str, int]:
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url="https://localhost:9444",
    ) as client:
        statuses = {
            "live": (await client.get("/health/live")).status_code,
            "ready": (await client.get("/health/ready")).status_code,
            "runtime": (await client.get("/api/v1/runtime")).status_code,
            "missing": (await client.get("/api/v1/missing")).status_code,
        }
        app.state.diagnostics = None
        statuses["unavailable"] = (
            await client.get("/health/ready")
        ).status_code
        app.state.diagnostics = _ReadyDiagnostics()
        return statuses


def test_create_server_app_suppresses_health_probes_and_keeps_errors_visible() -> (
    None
):
    expected_statuses = {
        "live": 200,
        "ready": 200,
        "runtime": 200,
        "missing": 404,
        "unavailable": 503,
    }

    info_stream = io.StringIO()
    info_sink = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(
            level="info", stream=info_stream, extra_sinks=(info_sink,)
        )
    )
    app = _make_server_app()
    assert asyncio.run(_request_server(app)) == expected_statuses

    info_events = info_sink.find(event="api.http.request")
    assert not [
        event
        for event in info_events
        if event.fields["route"] in ("/health/live", "/health/ready")
        and event.fields["status_code"] == 200
    ]
    runtime_events = [
        event
        for event in info_events
        if event.fields["route"] == "/api/v1/runtime"
        and event.fields["status_code"] == 200
    ]
    assert len(runtime_events) == 1
    assert runtime_events[0].level.value == "info"
    not_found_events = [
        event for event in info_events if event.fields["status_code"] == 404
    ]
    assert len(not_found_events) == 1
    assert not_found_events[0].level.value == "warning"
    unavailable_events = [
        event
        for event in info_events
        if event.fields["route"] == "/health/ready"
        and event.fields["status_code"] == 503
    ]
    assert len(unavailable_events) == 1
    assert unavailable_events[0].level.value == "error"

    debug_stream = io.StringIO()
    debug_sink = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(
            level="debug", stream=debug_stream, extra_sinks=(debug_sink,)
        )
    )
    assert asyncio.run(_request_server(app)) == expected_statuses

    debug_events = debug_sink.find(event="api.http.request")
    health_debug = [
        event
        for event in debug_events
        if event.fields["route"] in ("/health/live", "/health/ready")
        and event.fields["status_code"] == 200
    ]
    assert {event.fields["route"] for event in health_debug} == {
        "/health/live",
        "/health/ready",
    }
    assert all(event.level.value == "debug" for event in health_debug)


def test_invalid_quiet_configuration_is_rejected() -> None:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        del scope, receive, send

    with pytest.raises(ValueError):
        RequestLoggingMiddleware(app, quiet_routes={"healthz"})
    with pytest.raises(TypeError):
        RequestLoggingMiddleware(app, quiet_routes="/healthz")
    with pytest.raises(ValueError):
        RequestLoggingMiddleware(app, quiet_level="info")


def test_single_root_handler_emits_start_and_stop_once() -> None:
    stream = io.StringIO()
    runtime = configure_logging(
        LoggingRuntimeConfig(level="info", stream=stream)
    )
    root = logging.getLogger()
    assert len(root.handlers) == 1
    assert root.handlers[0] is runtime.handler
    isolate_uvicorn_loggers()
    isolate_uvicorn_loggers()

    logging.getLogger("pda_api.server").info("server.started")
    logging.getLogger("pda_api.server").info("server.stopped")
    logging.getLogger("uvicorn.error").info("uvicorn.started")
    logging.getLogger("uvicorn.error").info("uvicorn.stopped")

    output = stream.getvalue()
    assert output.count("server.started") == 1
    assert output.count("server.stopped") == 1
    assert output.count("uvicorn.started") == 1
    assert output.count("uvicorn.stopped") == 1
    lines = [line for line in output.splitlines() if line]
    assert len(lines) == 4
    assert logging.getLogger("pda_api.server").handlers == []
    assert logging.getLogger("uvicorn.error").handlers == []
