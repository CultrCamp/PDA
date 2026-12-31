"""Tests for the API HTTP request logging middleware (LOG-21)."""

from __future__ import annotations

import asyncio
import io
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx2
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from pda_api import server as server_module
from pda_api.logging_middleware import (
    RequestLoggingMiddleware,
    isolate_uvicorn_loggers,
    render_http_metrics,
    reset_http_metrics,
    restore_uvicorn_loggers,
)
from pda_api.server import create_server_app
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace
from pda_logging.testing import MemoryCaptureSink
from pda_persistence.env_config import ServerEnvConfig
from pda_persistence.install_config import InstallConfig, InstallConfigError
from test_auth import ORIGIN, Authenticator, raw_sessions, setup
from test_auth import fixture as auth_fixture
from test_auth_device_binding import register_device

SECRET_MARKERS = (
    "SYNTH_SECRET_SEGMENT",
    "SYNTH_SECRET_QUERY",
    "SYNTH_SECRET_COOKIE",
    "SYNTH_SECRET_AUTH",
    "SYNTH_SECRET_KEY",
    "SYNTH_SECRET_BODY",
    "SYNTH_SECRET_EXCEPTION_MESSAGE",
    "SYNTH_SECRET_RESPONSE",
    "SYNTH_SECRET_DETAIL",
)


@pytest.fixture(autouse=True)
def _isolated_logging() -> Iterator[None]:
    clear_trace()
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)
    restore_uvicorn_loggers()
    clear_trace()


def _configure() -> tuple[MemoryCaptureSink, io.StringIO]:
    stream = io.StringIO()
    sink = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(
            level="info",
            stream=stream,
            extra_sinks=(sink,),
        )
    )
    return sink, stream


def _make_app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware)

    @app.get("/items/{item_id}")
    async def get_item(item_id: str) -> dict[str, str]:
        return {"item_id": item_id}

    @app.post("/items/{item_id}")
    async def post_item(item_id: str, request: Request) -> dict[str, int]:
        body = await request.body()
        return {"item_id_len": len(item_id), "body_len": len(body)}

    @app.get("/items/{item_id}/sub/{part}")
    async def get_item_sub(item_id: str, part: str) -> dict[str, str]:
        return {"item_id": item_id, "part": part}

    @app.get("/denied/{item_id}")
    async def denied(item_id: str) -> dict[str, str]:
        del item_id
        raise HTTPException(status_code=403, detail="SYNTH_SECRET_DETAIL")

    @app.get("/failure/{item_id}")
    async def failure(item_id: str) -> dict[str, str]:
        del item_id
        raise RuntimeError("SYNTH_SECRET_EXCEPTION_MESSAGE")

    @app.get("/unavailable/{item_id}")
    async def unavailable(item_id: str) -> JSONResponse:
        del item_id
        return JSONResponse(
            status_code=503,
            content={"detail": "SYNTH_SECRET_RESPONSE"},
        )

    return app


def _assert_no_secret_markers(text: str) -> None:
    for marker in SECRET_MARKERS:
        assert marker not in text


def test_matched_route_logs_template_status_duration_and_trace_ids() -> None:
    sink, stream = _configure()
    app = _make_app()

    with TestClient(app) as client:
        response = client.get("/items/SYNTH_SECRET_SEGMENT?token=SYNTH_SECRET_QUERY")

    assert response.status_code == 200
    events = sink.find(event="api.http.request")
    assert len(events) == 1
    event = events[0]
    assert event.component == "api"
    assert event.level.value == "info"
    assert event.outcome == "ok"
    assert event.reason is None
    assert event.fields["method"] == "GET"
    assert event.fields["route"] == "/items/{item_id}"
    assert event.fields["status_code"] == 200
    assert isinstance(event.duration_ms, int)
    assert not isinstance(event.duration_ms, bool)
    assert event.duration_ms >= 0
    assert event.trace is not None
    for key in ("trace_id", "request_id", "span_id"):
        value = event.trace.get(key)
        assert isinstance(value, str) and value
    _assert_no_secret_markers(event.to_json() + stream.getvalue())


def test_client_x_request_id_is_never_echoed_and_request_id_is_server_generated() -> (
    None
):
    sink, stream = _configure()
    app = _make_app()

    safe_looking = "123e4567-e89b-12d3-a456-426614174000"
    with TestClient(app) as client:
        client.get("/items/one", headers={"X-Request-Id": safe_looking})
        client.get(
            "/items/two",
            headers={"X-Request-Id": "SYNTH_SECRET_QUERY"},
        )

    events = sink.find(event="api.http.request")
    assert len(events) == 2
    request_ids: list[str] = []
    for event in events:
        assert event.trace is not None
        request_id = event.trace["request_id"]
        assert isinstance(request_id, str)
        assert request_id
        assert request_id != safe_looking
        assert request_id != "SYNTH_SECRET_QUERY"
        request_ids.append(request_id)
    assert len(set(request_ids)) == 2
    combined = "".join(event.to_json() for event in events) + stream.getvalue()
    assert safe_looking not in combined
    _assert_no_secret_markers(combined)


def test_route_template_with_parameters_survives_redaction() -> None:
    sink, stream = _configure()
    app = _make_app()

    with TestClient(app) as client:
        response = client.get("/items/SYNTH_SECRET_SEGMENT/sub/SYNTH_SECRET_KEY")

    assert response.status_code == 200
    events = sink.find(event="api.http.request")
    assert len(events) == 1
    event = events[0]
    assert event.fields["route"] == "/items/{item_id}/sub/{part}"
    combined = event.to_json() + stream.getvalue()
    assert "/SYNTH_SECRET_SEGMENT" not in combined
    assert "SYNTH_SECRET_KEY" not in combined


def test_unmatched_route_logs_constant_and_never_raw_url() -> None:
    sink, stream = _configure()
    app = _make_app()

    with TestClient(app) as client:
        response = client.get("/missing/SYNTH_SECRET_SEGMENT?token=SYNTH_SECRET_QUERY")

    assert response.status_code == 404
    events = sink.find(event="api.http.request")
    assert len(events) == 1
    event = events[0]
    assert event.fields["route"] == "<unmatched>"
    assert event.fields["status_code"] == 404
    assert event.level.value == "warning"
    assert event.outcome == "failed"
    assert event.reason == "not_found"
    combined = event.to_json() + stream.getvalue()
    assert "/missing/" not in combined
    _assert_no_secret_markers(combined)


@pytest.mark.parametrize(
    ("method", "path", "expected_status", "expected_route", "expected_level"),
    [
        ("GET", "/items/SYNTH_SECRET_SEGMENT", 200, "/items/{item_id}", "info"),
        ("POST", "/items/SYNTH_SECRET_SEGMENT", 200, "/items/{item_id}", "info"),
        ("GET", "/denied/SYNTH_SECRET_SEGMENT", 403, "/denied/{item_id}", "warning"),
        ("GET", "/failure/SYNTH_SECRET_SEGMENT", 500, "/failure/{item_id}", "error"),
        (
            "GET",
            "/unavailable/SYNTH_SECRET_SEGMENT",
            503,
            "/unavailable/{item_id}",
            "error",
        ),
    ],
)
def test_sensitive_request_data_is_never_logged(
    method: str,
    path: str,
    expected_status: int,
    expected_route: str,
    expected_level: str,
) -> None:
    sink, stream = _configure()
    app = _make_app()
    headers = {
        "Cookie": "session=SYNTH_SECRET_COOKIE",
        "Authorization": "Bearer SYNTH_SECRET_AUTH",
        "X-Api-Key": "SYNTH_SECRET_KEY",
        "X-Request-Id": "SYNTH_SECRET_KEY",
    }
    body = {"secret": "SYNTH_SECRET_BODY"}

    with TestClient(app, raise_server_exceptions=False) as client:
        if method == "POST":
            response = client.post(
                f"{path}?token=SYNTH_SECRET_QUERY",
                headers=headers,
                json=body,
            )
        else:
            response = client.get(
                f"{path}?token=SYNTH_SECRET_QUERY",
                headers=headers,
            )

    assert response.status_code == expected_status
    events = sink.find(event="api.http.request")
    assert len(events) == 1
    event = events[0]
    assert event.fields["method"] == method
    assert event.fields["route"] == expected_route
    assert event.fields["status_code"] == expected_status
    assert event.level.value == expected_level
    combined = event.to_json() + stream.getvalue()
    assert "/SYNTH_SECRET_SEGMENT" not in combined
    _assert_no_secret_markers(combined)


def test_unhandled_exception_logs_once_and_reraises() -> None:
    sink, stream = _configure()
    app = _make_app()

    with TestClient(app) as client, pytest.raises(RuntimeError):
        client.get("/failure/SYNTH_SECRET_SEGMENT?token=SYNTH_SECRET_QUERY")

    events = sink.find(event="api.http.request")
    assert len(events) == 1
    event = events[0]
    assert event.level.value == "error"
    assert event.outcome == "failed"
    assert event.reason == "internal_error"
    assert event.fields["status_code"] == 500
    assert event.fields["route"] == "/failure/{item_id}"
    assert event.fields["error_class"] == "RuntimeError"
    combined = event.to_json() + stream.getvalue()
    assert "RuntimeError" in combined
    _assert_no_secret_markers(combined)


def test_isolate_uvicorn_loggers_routes_through_root_without_duplicates() -> None:
    sink, stream = _configure()
    removed_buffers: list[io.StringIO] = []
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        buffer = io.StringIO()
        removed_buffers.append(buffer)
        logger.addHandler(logging.StreamHandler(buffer))
        logger.propagate = False
        logger.setLevel(logging.DEBUG)

    isolate_uvicorn_loggers()
    isolate_uvicorn_loggers()

    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        logger = logging.getLogger(name)
        assert logger.handlers == []
        assert logger.propagate is True
        assert logger.level == logging.NOTSET

    logging.getLogger("uvicorn").info("uvicorn-root-marker")
    logging.getLogger("uvicorn.error").warning("uvicorn-warning-marker")
    logging.getLogger("uvicorn.access").info(
        '127.0.0.1 - "GET /secret/SYNTH_SECRET_SEGMENT?token=SYNTH_SECRET_QUERY '
        'HTTP/1.1" 200'
    )

    output = stream.getvalue()
    assert output.count("uvicorn-root-marker") == 1
    assert output.count("uvicorn-warning-marker") == 1
    assert "127.0.0.1" not in output
    assert "/secret/" not in output
    _assert_no_secret_markers(output)
    assert all(buffer.getvalue() == "" for buffer in removed_buffers)
    assert sink.find(component="uvicorn")


def test_create_server_app_installs_request_logging_middleware() -> None:
    config = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_database": "pda",
            "postgres_username": "owner",
        }
    )
    app = create_server_app(config, config_path=Path("config.yaml"))

    middleware_classes = [middleware.cls for middleware in app.user_middleware]
    assert RequestLoggingMiddleware in middleware_classes
    # Existing request_context middleware stays outermost so the response
    # X-Trace-Id / request.state.trace_id contract is preserved.
    assert middleware_classes[0] is not RequestLoggingMiddleware


def test_isolate_uvicorn_loggers_drops_websocket_handshake_access_records() -> None:
    sink, stream = _configure()
    isolate_uvicorn_loggers()
    logger = logging.getLogger("uvicorn.error")
    logger.setLevel(logging.INFO)

    logger.info(
        '%s - "WebSocket %s" [accepted]',
        "127.0.0.1:51234",
        "/ws/SYNTH_SECRET_SEGMENT?token=SYNTH_SECRET_QUERY",
    )
    logger.info(
        '%s - "WebSocket %s" 403',
        "127.0.0.1:51234",
        "/ws/SYNTH_SECRET_SEGMENT?token=SYNTH_SECRET_QUERY",
    )
    logger.info(
        '%s - "WebSocket %s" %d',
        "127.0.0.1:51234",
        "/ws/SYNTH_SECRET_SEGMENT?token=SYNTH_SECRET_QUERY",
        403,
    )

    output = stream.getvalue()
    assert "127.0.0.1" not in output
    assert "/ws/" not in output
    assert "SYNTH_SECRET_SEGMENT" not in output
    _assert_no_secret_markers(output)
    assert sink.find(component="uvicorn") == []


def test_isolate_uvicorn_loggers_strips_raw_exception_details() -> None:
    sink, stream = _configure()
    isolate_uvicorn_loggers()
    logger = logging.getLogger("uvicorn.error")
    logger.setLevel(logging.ERROR)

    try:
        raise RuntimeError("SYNTH_SECRET_EXCEPTION_MESSAGE")
    except RuntimeError as exc:
        logger.error("Exception in ASGI application\n", exc_info=exc)

    try:
        raise ValueError("SYNTH_SECRET_EXCEPTION_MESSAGE")
    except ValueError as exc:
        record = logger.makeRecord(
            logger.name,
            logging.ERROR,
            __file__,
            0,
            "Exception in ASGI application",
            (),
            (type(exc), exc, exc.__traceback__),
        )
        record.exc_text = (
            "Traceback (most recent call last): SYNTH_SECRET_EXCEPTION_MESSAGE"
        )
        logger.handle(record)

    output = stream.getvalue()
    assert "Exception in ASGI application" in output
    assert "exception_class=RuntimeError" in output
    assert "exception_class=ValueError" in output
    assert "SYNTH_SECRET_EXCEPTION_MESSAGE" not in output
    assert "Traceback" not in output
    _assert_no_secret_markers(output)
    events = sink.find(component="uvicorn")
    assert len(events) == 2
    combined = "".join(event.to_json() for event in events)
    assert "SYNTH_SECRET_EXCEPTION_MESSAGE" not in combined
    assert "Traceback" not in combined


def test_configure_logging_enables_api_http_request_events(
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_database": "pda",
            "postgres_username": "owner",
        }
    )
    configure_logging(LoggingRuntimeConfig(level="debug"))
    app = create_server_app(config, config_path=Path("config.yaml"))

    async def request() -> int:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://localhost:9444",
        ) as client:
            response = await client.get("/health/live?token=SYNTH_SECRET_QUERY")
            return response.status_code

    assert asyncio.run(request()) == 200
    output = capsys.readouterr().err
    assert "api.http.request" in output
    assert "route=/health/live" in output
    assert " DEBUG api api.http.request " in output
    assert "SYNTH_SECRET_QUERY" not in output


def test_create_server_app_from_config_bootstrap_installs_request_logging(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_app = FastAPI()
    monkeypatch.setattr(
        server_module,
        "resolve_config_path",
        lambda explicit=None: tmp_path / "config.yaml",
    )
    def missing_config(_path: Path) -> InstallConfig:
        raise InstallConfigError("config_missing", "missing")

    monkeypatch.setattr(
        server_module, "load_install_config_for_boot", missing_config
    )
    monkeypatch.setattr(
        server_module,
        "create_bootstrap_setup_app",
        lambda **kwargs: bootstrap_app,
    )

    app = server_module.create_server_app_from_config()

    assert app is bootstrap_app
    middleware_classes = [middleware.cls for middleware in app.user_middleware]
    assert RequestLoggingMiddleware in middleware_classes


def test_run_bootstrap_setup_installs_request_logging_and_disables_uvicorn_log_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bootstrap_app = FastAPI()
    monkeypatch.setattr(
        server_module,
        "create_bootstrap_setup_app",
        lambda **kwargs: bootstrap_app,
    )
    captured: dict[str, Any] = {}

    class FakeServer:
        def __init__(self, config: Any) -> None:
            captured["config"] = config

        def run(self) -> None:
            pass

    monkeypatch.setattr(server_module.uvicorn, "Server", FakeServer)

    saved = server_module._run_bootstrap_setup(
        tmp_path / "config.yaml",
        tmp_path / "key.pem",
        tmp_path / "cert.pem",
    )

    assert saved is False
    config = captured["config"]
    assert config.log_config is None
    middleware_classes = [
        middleware.cls for middleware in bootstrap_app.user_middleware
    ]
    assert RequestLoggingMiddleware in middleware_classes


def test_create_server_app_preserves_trace_header_and_matches_event_trace() -> None:
    stream = io.StringIO()
    sink = MemoryCaptureSink()
    configure_logging(
        LoggingRuntimeConfig(level="debug", stream=stream, extra_sinks=(sink,))
    )
    config = ServerEnvConfig.model_validate(
        {
            "postgres_host": "db.example.test",
            "postgres_database": "pda",
            "postgres_username": "owner",
        }
    )
    app = create_server_app(config, config_path=Path("config.yaml"))

    async def request() -> tuple[int, str | None]:
        async with httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=app),
            base_url="https://localhost:9444",
        ) as client:
            response = await client.get("/health/live?token=SYNTH_SECRET_QUERY")
            return response.status_code, response.headers.get("x-trace-id")

    status, trace_header = asyncio.run(request())
    assert status == 200
    assert trace_header is not None
    events = sink.find(event="api.http.request")
    assert len(events) == 1
    event = events[0]
    assert event.fields["route"] == "/health/live"
    assert event.fields["method"] == "GET"
    assert event.fields["status_code"] == 200
    assert event.level.value == "debug"
    assert event.trace is not None
    assert event.trace["trace_id"] == trace_header
    _assert_no_secret_markers(event.to_json() + stream.getvalue())


def test_bounded_enum_http_metrics_use_route_template_and_outcome() -> None:
    reset_http_metrics()
    try:
        _sink, _stream = _configure()
        app = _make_app()

        with TestClient(app) as client:
            assert (
                client.get(
                    "/items/SYNTH_SECRET_SEGMENT?token=SYNTH_SECRET_QUERY"
                ).status_code
                == 200
            )
            assert client.get("/denied/SYNTH_SECRET_SEGMENT").status_code == 403

        metrics = render_http_metrics()
        assert (
            'pda_http_requests_total{method="GET",route="/items/{item_id}",outcome="ok"} 1'
            in metrics
        )
        assert (
            'pda_http_requests_total{method="GET",route="/denied/{item_id}",outcome="denied"} 1'
            in metrics
        )
        assert (
            'pda_http_request_duration_seconds_count{method="GET",route="/items/{item_id}",outcome="ok"} 1'
            in metrics
        )
        assert (
            'pda_http_request_duration_seconds_sum{method="GET",route="/items/{item_id}",outcome="ok"}'
            in metrics
        )
        assert "SYNTH_SECRET_SEGMENT" not in metrics
        assert "SYNTH_SECRET_QUERY" not in metrics
        _assert_no_secret_markers(metrics)
    finally:
        reset_http_metrics()


def test_request_state_session_and_device_ids_are_logged_as_uuid_fields() -> None:
    sink, _stream = _configure()
    session_id = "11111111-1111-4111-8111-111111111111"
    device_id = "22222222-2222-4222-8222-222222222222"
    app = FastAPI()
    app.add_middleware(RequestLoggingMiddleware)

    @app.get("/session-bound")
    async def session_bound(request: Request) -> dict[str, bool]:
        request.state.auth_session_id = UUID(session_id)
        request.state.auth_device_id = UUID(device_id)
        return {"ok": True}

    @app.get("/session-unbound")
    async def session_unbound(request: Request) -> dict[str, bool]:
        request.state.auth_session_id = UUID(session_id)
        request.state.auth_device_id = None
        return {"ok": True}

    @app.get("/anonymous")
    async def anonymous() -> dict[str, bool]:
        return {"ok": True}

    with TestClient(app) as client:
        assert client.get("/session-bound").status_code == 200
        assert client.get("/session-unbound").status_code == 200
        assert client.get("/anonymous").status_code == 200

    events = sink.find(event="api.http.request")
    assert len(events) == 3
    bound = next(event for event in events if event.fields["route"] == "/session-bound")
    assert bound.fields["auth_session_id"] == session_id
    assert bound.fields["device_id"] == device_id
    unbound = next(
        event for event in events if event.fields["route"] == "/session-unbound"
    )
    assert unbound.fields["auth_session_id"] == session_id
    assert "device_id" not in unbound.fields
    anonymous_event = next(
        event for event in events if event.fields["route"] == "/anonymous"
    )
    assert "auth_session_id" not in anonymous_event.fields
    assert "device_id" not in anonymous_event.fields


def test_authenticated_api_requests_log_auth_session_and_device_ids() -> None:
    sink, _stream = _configure()
    app, store, token = auth_fixture()
    app.add_middleware(RequestLoggingMiddleware)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        level0_session = raw_sessions(store)[0]
        assert client.get("/api/v1/settings/expression").status_code == 200

    level0 = sink.find(event="api.http.request")[-1]
    assert level0.fields["route"] == "/api/v1/settings/expression"
    assert level0.fields["auth_session_id"] == str(level0_session.id)
    assert "device_id" not in level0.fields

    sink, _stream = _configure()
    app, _store, token = auth_fixture()
    app.add_middleware(RequestLoggingMiddleware)
    with TestClient(app, base_url=ORIGIN) as client:
        assert setup(client, token, Authenticator()).status_code == 200
        registered, _key = register_device(client)
        # The Level 1 request is denied without Device Proof, but the auth
        # session and registered device row identifiers are still logged.
        denied = client.get("/api/v1/settings/expression")
        assert denied.status_code == 401
        assert denied.json()["code"] == "device_proof_required"

    level1 = sink.find(event="api.http.request")[-1]
    assert level1.fields["route"] == "/api/v1/settings/expression"
    assert level1.fields["auth_session_id"] == registered["session_id"]
    assert level1.fields["device_id"] == registered["device_id"]
    assert level1.outcome == "denied"
