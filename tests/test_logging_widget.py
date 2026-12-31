"""Widget render failure diagnostics (LOG-30, spec §14)."""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest

import pda_mcp.widgets as widgets_module
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.context import clear_trace
from pda_logging.testing import MemoryCaptureSink
from pda_mcp.manager import MCPManager
from pda_mcp.model import IntegrationCreate, IntegrationKind
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.widgets import (
    WidgetEngine,
    WidgetRenderArguments,
    WidgetRenderError,
    WidgetRequest,
    build_widget_render_tool,
)
from pda_security.tools import Trace

HTTP_HOST = "mcp.example.test"


@pytest.fixture(autouse=True)
def _clean_logging_state() -> Iterator[None]:
    clear_trace()
    shutdown_logging(timeout=2.0)
    yield
    shutdown_logging(timeout=2.0)
    clear_trace()


@pytest.fixture
def capture() -> Iterator[tuple[MemoryCaptureSink, io.StringIO]]:
    sink = MemoryCaptureSink()
    stream = io.StringIO()
    configure_logging(LoggingRuntimeConfig(stream=stream, extra_sinks=[sink]))
    yield sink, stream


async def _setup() -> tuple[UUID, InMemoryIntegrationStore]:
    store = InMemoryIntegrationStore()
    manager = MCPManager(store)

    async def discover(integration, config):
        del integration, config
        return [{"inputSchema": {"type": "object"}, "name": "status"}]

    async def widgets(integration, config):
        del integration, config
        return [
            {
                "widget_id": "card",
                "mode": "template",
                "template": "<section><p>{{ state }}</p></section>",
                "version": 3,
            },
            {
                "widget_id": "guide",
                "mode": "guideline",
                "guideline": "render status cards",
                "version": 2,
            },
        ]

    manager.discover = discover
    manager.discover_widgets = widgets
    owner = uuid4()
    await manager.register(
        owner,
        IntegrationCreate(
            label="monitoring",
            kind=IntegrationKind.MCP_HTTP,
            endpoint=f"https://{HTTP_HOST}/mcp",
        ),
    )
    return owner, store


def test_widget_render_failed_reports_all_seven_stages(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sink, _stream = capture

    async def exercise() -> None:
        owner, store = await _setup()
        engine = WidgetEngine(store)
        cases: list[tuple[str, WidgetRequest, str]] = [
            (
                "lookup",
                WidgetRequest(mode="template", widget_id="missing"),
                "widget_not_found",
            ),
            (
                "mode_check",
                WidgetRequest(mode="template", widget_id="guide"),
                "widget_mode_mismatch",
            ),
            (
                "data",
                WidgetRequest(
                    mode="guideline",
                    widget_id="guide",
                    source={
                        "blocks": [{"type": "text", "text": {"$ref": "missing"}}]
                    },
                    data={},
                ),
                "widget_data_missing",
            ),
            (
                "validate",
                WidgetRequest(mode="generated", template="x" * 65537),
                "template_too_large",
            ),
            (
                "render",
                WidgetRequest(mode="generated", template="{% if %}"),
                "render_syntax_error",
            ),
        ]
        for stage, request, reason in cases:
            before = len(sink.find(event="widget.render.failed"))
            with pytest.raises(WidgetRenderError):
                await engine.render(owner, request)
            events = sink.find(event="widget.render.failed")
            assert len(events) == before + 1
            event = events[-1]
            assert event.component == "widget"
            assert event.level == "warning"
            assert event.outcome == "failed"
            assert event.fields["stage"] == stage
            assert event.fields["reason"] == reason
            assert event.reason == reason
            assert event.fields["mode"] == request.mode
            assert event.fields["is_generated"] is (request.mode == "generated")
            assert isinstance(event.fields["duration_ms"], int)
            assert event.fields["duration_ms"] >= 0
            assert event.duration_ms == event.fields["duration_ms"]
            if stage == "mode_check":
                assert event.fields["widget_id"] == "guide"
                assert event.fields["widget_version"] == 2

        original_sanitize = widgets_module.sanitize_html

        def broken_sanitize(value: str) -> str:
            del value
            raise RuntimeError("SECRET_UNSANITIZED_HTML")

        monkeypatch.setattr(widgets_module, "sanitize_html", broken_sanitize)
        with pytest.raises(WidgetRenderError):
            await engine.render(
                owner,
                WidgetRequest(mode="generated", template="<p>ok</p>"),
            )
        monkeypatch.setattr(widgets_module, "sanitize_html", original_sanitize)
        event = sink.find(event="widget.render.failed")[-1]
        assert event.fields["stage"] == "sanitize"
        assert event.fields["reason"] == "sanitize_failed"
        assert event.fields["widget_id"] == "generated"
        assert isinstance(event.fields["duration_ms"], int)

        def broken_persist(rendered: object) -> None:
            del rendered
            raise RuntimeError("SECRET_PERSIST")

        tool = build_widget_render_tool(
            engine,
            owner,
            on_rendered=broken_persist,
        )
        trace = Trace(
            correlation_id=uuid4(),
            request_id=uuid4(),
            job_id=uuid4(),
        )
        with pytest.raises(RuntimeError):
            await tool.invoke(
                WidgetRenderArguments(
                    resource_id="widget",
                    mode="generated",
                    template="<p>ok</p>",
                    data={},
                ),
                trace,
            )
        event = sink.find(event="widget.render.failed")[-1]
        assert event.fields["stage"] == "persist"
        assert event.fields["reason"] == "persist_failed"
        assert event.fields["mode"] == "generated"
        assert event.fields["widget_id"] == "generated"
        assert event.fields["is_generated"] is True
        assert isinstance(event.fields["duration_ms"], int)

    asyncio.run(exercise())


def test_widget_render_failed_never_logs_template_data_html_or_user_text(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sink, stream = capture
    template_secret = "TEMPLATE_SECRET_520"
    data_secret = "DATA_SECRET_520"
    html_secret = "UNSANITIZED_HTML_SECRET_520 <script>alert(1)</script>"
    user_secret = "USER_TEXT_SECRET_520 <script>"
    exception_secret = "EXTERNAL_EXCEPTION_SECRET_520"

    async def exercise() -> None:
        owner, store = await _setup()
        engine = WidgetEngine(store)

        with pytest.raises(WidgetRenderError):
            await engine.render(
                owner,
                WidgetRequest(
                    mode="generated",
                    template=f"{{% if %}}{template_secret}",
                    data={"value": data_secret},
                ),
            )
        with pytest.raises(WidgetRenderError):
            await engine.render(
                owner,
                WidgetRequest(
                    mode="generated",
                    template="{{ " + template_secret + " }}",
                    data={"value": data_secret},
                ),
            )
        with pytest.raises(WidgetRenderError):
            await engine.render(
                owner,
                WidgetRequest(
                    mode="template",
                    widget_id=user_secret,
                    data={"value": data_secret},
                ),
            )

        original_sanitize = widgets_module.sanitize_html

        def broken_sanitize(value: str) -> str:
            del value
            raise RuntimeError(f"{exception_secret} {html_secret}")

        monkeypatch.setattr(widgets_module, "sanitize_html", broken_sanitize)
        with pytest.raises(WidgetRenderError):
            await engine.render(
                owner,
                WidgetRequest(
                    mode="generated",
                    template="<p>{{ value|safe }}</p>",
                    data={"value": html_secret},
                ),
            )
        monkeypatch.setattr(widgets_module, "sanitize_html", original_sanitize)

        def broken_render(*args: object, **kwargs: object) -> str:
            del args, kwargs
            raise RuntimeError(exception_secret)

        monkeypatch.setattr(widgets_module, "render_template", broken_render)
        with pytest.raises(WidgetRenderError):
            await engine.render(
                owner,
                WidgetRequest(
                    mode="generated",
                    template=f"<p>{template_secret}</p>",
                    data={"value": data_secret},
                ),
            )

    asyncio.run(exercise())
    events = sink.find(event="widget.render.failed")
    assert len(events) >= 5
    serialized = "\n".join(
        json.dumps(event.to_dict(), ensure_ascii=False) for event in events
    )
    output = stream.getvalue()
    for secret in (
        template_secret,
        data_secret,
        html_secret,
        user_secret,
        exception_secret,
    ):
        assert secret not in serialized
        assert secret not in output
