"""Chat turn seam: widget.render compact metadata, artifacts, failures (FR-06/11, ADR-015)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Mapping
from dataclasses import replace
from typing import Any, cast
from uuid import uuid4

import pytest

from pda_agent_runtime.llm_gateway import LLMGateway
from pda_agent_runtime.llm_slot import LLMSlotStore
from pda_agent_runtime.main_agent import MainAgent
from pda_logging.content import ContentCategory, ContentSinkProtocol
from pda_mcp.manager import MCPManager
from pda_mcp.model import IntegrationCreate, IntegrationKind, IntegrationSource
from pda_mcp.store import InMemoryIntegrationStore
from pda_mcp.transports import MockMCPTransport
from pda_mcp.widgets import WidgetEngine
from pda_persistence.parts import TextPart, WidgetRecord
from pda_persistence.postgres import PostgresChat
from pda_persistence.tools import MemoryToolStore
from pda_providers.llm import LLMToolCall
from pda_security.service import ToolService
from pda_security.tools import ToolRegistry
from pda_worker.chat import ChatWorker
from pda_worker.chat_tools import UNTRUSTED_RESULT_PREFIX, tool_alias
from test_chat_tool_loop import (
    MODEL,
    _claim,
    _FakeStore,
    _ScriptedProvider,
)


async def _widget_manager(
    owner,
    *,
    widgets: list[dict[str, object]],
    results: dict[str, dict[str, object]],
) -> tuple[MCPManager, InMemoryIntegrationStore]:
    integrations = InMemoryIntegrationStore()
    transport = MockMCPTransport(
        tools=[{"name": "status", "description": "Read status"}],
        widgets=widgets,
        results=results,
    )
    manager = MCPManager(
        integrations,
        transport_factory=lambda _, _secret: transport,
    )
    await manager.register(
        owner,
        IntegrationCreate(
            label="monitoring",
            kind=IntegrationKind.MCP_HTTP,
            endpoint="https://mcp.example.test/mcp",
            config_schema={"tool_effects": {"status": "server_read"}},
        ),
        source=IntegrationSource.BUNDLED,
    )
    return manager, integrations


class _RecordingContentSink:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def write_content(self, record: Mapping[str, Any]) -> None:
        self.records.append(dict(record))


def _chat_worker(
    tmp_path,
    owner,
    claim,
    store,
    provider,
    *,
    engine: WidgetEngine,
    manager: MCPManager,
    tool_store: MemoryToolStore | None = None,
    chat_logging: bool = False,
    content_sink: ContentSinkProtocol | None = None,
) -> tuple[ChatWorker, MemoryToolStore]:
    tool_store = tool_store or MemoryToolStore()
    gateway = LLMGateway(
        provider,
        slot_store=LLMSlotStore.initialize(
            tmp_path / f"slot-{uuid4()}", subscription_id=owner
        ),
        timeout_seconds=2,
    )
    return (
        ChatWorker(
            cast(PostgresChat, store),
            MainAgent(gateway, MODEL),
            owner,
            widget_engine=engine,
            tool_service=ToolService(tool_store, ToolRegistry()),
            mcp_manager=manager,
            chat_logging=chat_logging,
            content_sink=content_sink,
        ),
        tool_store,
    )


def test_data_tool_then_widget_render_returns_compact_metadata_and_stores_widget(
    tmp_path,
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager, integrations = await _widget_manager(
            owner,
            widgets=[
                {
                    "widget_id": "card",
                    "mode": "template",
                    "template": "<p>{{ state }}</p>",
                    "version": 2,
                }
            ],
            results={"status": {"state": "<b>ok</b>"}},
        )
        engine = WidgetEngine(integrations)
        data_alias = tool_alias("monitoring.status")
        widget_alias = tool_alias("widget.render")
        provider = _ScriptedProvider(
            [
                {
                    "tool_calls": (
                        LLMToolCall(
                            id="call-data",
                            name=data_alias,
                            arguments='{"payload":{}}',
                        ),
                    )
                },
                {
                    "tool_calls": (
                        LLMToolCall(
                            id="call-widget",
                            name=widget_alias,
                            arguments=(
                                '{"mode":"template","widget_id":"card",'
                                '"data":{"state":"<b>ok</b>"},'
                                '"placement":"screen"}'
                            ),
                        ),
                    )
                },
                {
                    "deltas": (
                        '{"version":1,"chat":"상태입니다.","voice":"상태입니다."}',
                    )
                },
            ]
        )
        claim = _claim(owner)
        store = _FakeStore(claim=claim, history=[("user", "상태 알려줘")])
        worker, tool_store = _chat_worker(
            tmp_path,
            owner,
            claim,
            store,
            provider,
            engine=engine,
            manager=manager,
        )

        assert await worker.tick() is True
        widget_tools = [
            tool for tool in provider.requests[1].tools if tool.name == widget_alias
        ]
        assert len(widget_tools) == 1
        parameters = widget_tools[0].parameters
        assert isinstance(parameters, dict)
        properties = parameters.get("properties")
        assert isinstance(properties, dict)
        assert "placement" not in properties
        assert "placement" not in widget_tools[0].description.lower()
        widget_message = next(
            message
            for message in provider.requests[2].messages
            if message.role == "tool" and message.tool_call_id == "call-widget"
        )
        assert widget_message.text.startswith(UNTRUSTED_RESULT_PREFIX)
        assert '"rendered":true' in widget_message.text
        assert '"widget_id":"card"' in widget_message.text
        assert '"version":2' in widget_message.text
        assert '"placement"' not in widget_message.text
        assert '"html"' not in widget_message.text
        assert "<p>" not in widget_message.text
        assert '"template":' not in widget_message.text
        assert '"guideline":' not in widget_message.text
        assert '"source":' not in widget_message.text
        assert '"data":' not in widget_message.text
        assert "<b>ok</b>" not in widget_message.text

        stored = store.parts[-1]
        assert stored[0] == TextPart(text="상태입니다.")
        assert isinstance(stored[1], WidgetRecord)
        widget = stored[1]
        assert widget.part.widget_id == "card"
        assert widget.part.mode == "template"
        assert not hasattr(widget.part, "placement")
        assert "placement" not in widget.part.model_dump(mode="json")
        assert widget.part.widget_version == 2
        assert widget.part.html == "<p>&lt;b&gt;ok&lt;/b&gt;</p>"
        assert widget.template == "<p>{{ state }}</p>"
        assert widget.data == {"state": "<b>ok</b>"}
        assert widget.guideline is None
        assert widget.source is None
        assert store.finished == [("chat.completed", "상태입니다.", None)]

        widget_audits = [
            audit for audit in tool_store.audit if audit.tool_id == "widget.render"
        ]
        assert [audit.event for audit in widget_audits] == [
            "proposed",
            "claimed",
            "succeeded",
        ]
        assert all(audit.namespace == "widget" for audit in widget_audits)
        assert all(
            audit.trace.correlation_id == claim.turn.trace_id
            and audit.trace.job_id == claim.turn.id
            for audit in widget_audits
        )

    asyncio.run(exercise())


def test_widget_render_guideline_mode_stores_guideline_source_and_data(
    tmp_path,
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager, integrations = await _widget_manager(
            owner,
            widgets=[
                {
                    "widget_id": "guide",
                    "mode": "guideline",
                    "guideline": "show status cards",
                    "version": 3,
                }
            ],
            results={},
        )
        engine = WidgetEngine(integrations)
        widget_alias = tool_alias("widget.render")
        source = {
            "title": "Status",
            "blocks": [{"type": "text", "text": {"$ref": "state"}}],
        }
        provider = _ScriptedProvider(
            [
                {
                    "tool_calls": (
                        LLMToolCall(
                            id="call-widget",
                            name=widget_alias,
                            arguments=(
                                '{"mode":"guideline","widget_id":"guide",'
                                f'"source":{json.dumps(source)},'
                                '"data":{"state":"ok"}}'
                            ),
                        ),
                    )
                },
                {"deltas": ("가이드입니다.",)},
            ]
        )
        claim = _claim(owner)
        store = _FakeStore(claim=claim, history=[("user", "상태")])
        worker, _ = _chat_worker(
            tmp_path,
            owner,
            claim,
            store,
            provider,
            engine=engine,
            manager=manager,
        )

        assert await worker.tick() is True
        stored = store.parts[-1]
        assert stored[0] == TextPart(text="가이드입니다.")
        widget = stored[1]
        assert isinstance(widget, WidgetRecord)
        assert widget.part.widget_id == "guide"
        assert widget.part.mode == "guideline"
        assert not hasattr(widget.part, "placement")
        assert "placement" not in widget.part.model_dump(mode="json")
        assert widget.part.widget_version == 3
        assert "Status" in widget.part.html
        assert "ok" in widget.part.html
        assert widget.guideline == "show status cards"
        assert widget.source == source
        assert widget.data == {"state": "ok"}
        assert widget.template is None

    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["render_failed", "render_timeout"])
def test_widget_render_failure_or_timeout_omits_widget_and_keeps_text(
    tmp_path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager, integrations = await _widget_manager(
            owner,
            widgets=[
                {
                    "widget_id": "card",
                    "mode": "template",
                    "template": "<p>{{ state }}</p>",
                }
            ],
            results={},
        )
        if failure == "render_timeout":

            def slow_render(*args: object, **kwargs: object) -> str:
                del args, kwargs
                time.sleep(0.2)
                return "<p>late</p>"

            monkeypatch.setattr("pda_mcp.widgets.render_template", slow_render)
            engine = WidgetEngine(integrations, timeout_seconds=0.01)
        else:
            engine = WidgetEngine(integrations)
        widget_alias = tool_alias("widget.render")
        widget_id = "missing" if failure == "render_failed" else "card"
        provider = _ScriptedProvider(
            [
                {
                    "tool_calls": (
                        LLMToolCall(
                            id="call-widget",
                            name=widget_alias,
                            arguments=(
                                '{"mode":"template",'
                                f'"widget_id":"{widget_id}",'
                                '"data":{"state":"ok"}}'
                            ),
                        ),
                    )
                },
                {"deltas": ("텍스트만 유지합니다.",)},
            ]
        )
        claim = _claim(owner)
        store = _FakeStore(claim=claim, history=[("user", "상태")])
        worker, tool_store = _chat_worker(
            tmp_path,
            owner,
            claim,
            store,
            provider,
            engine=engine,
            manager=manager,
        )

        assert await worker.tick() is True
        tool_message = next(
            message
            for message in provider.requests[1].messages
            if message.role == "tool"
        )
        expected_code = (
            "tool_timeout" if failure == "render_timeout" else "tool_adapter_failed"
        )
        expected_audit = (
            "execution_timeout" if failure == "render_timeout" else "execution_failed"
        )
        assert f'"code":"{expected_code}"' in tool_message.text
        assert store.parts[-1] == (TextPart(text="텍스트만 유지합니다."),)
        assert store.finished == [("chat.completed", "텍스트만 유지합니다.", None)]
        widget_audits = [
            audit for audit in tool_store.audit if audit.tool_id == "widget.render"
        ]
        assert [audit.event for audit in widget_audits] == [
            "proposed",
            "claimed",
            "unknown",
        ]
        assert widget_audits[-1].code == expected_audit

    asyncio.run(exercise())


def test_duplicate_widget_render_tool_calls_attach_one_widget(tmp_path) -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager, integrations = await _widget_manager(owner, widgets=[], results={})
        engine = WidgetEngine(integrations)
        widget_alias = tool_alias("widget.render")
        template = '<div class="empty-card"></div>'
        arguments = json.dumps(
            {"mode": "generated", "template": template, "data": {}},
            separators=(",", ":"),
        )
        provider = _ScriptedProvider(
            [
                {
                    "tool_calls": (
                        LLMToolCall(
                            id="call-widget-1",
                            name=widget_alias,
                            arguments=arguments,
                        ),
                    )
                },
                {
                    "tool_calls": (
                        LLMToolCall(
                            id="call-widget-2",
                            name=widget_alias,
                            arguments=arguments,
                        ),
                    )
                },
                {"deltas": ("빈 카드 하나 보내드렸습니다.",)},
            ]
        )
        claim = _claim(owner)
        store = _FakeStore(claim=claim, history=[("user", "빈 카드 하나 만들어 줘")])
        worker, _ = _chat_worker(
            tmp_path,
            owner,
            claim,
            store,
            provider,
            engine=engine,
            manager=manager,
        )

        assert await worker.tick() is True
        stored = store.parts[-1]
        assert stored[0] == TextPart(text="빈 카드 하나 보내드렸습니다.")
        widgets = [part for part in stored if isinstance(part, WidgetRecord)]
        assert len(widgets) == 1
        assert widgets[0].part.mode == "generated"
        assert widgets[0].part.html == template
        assert store.finished == [
            ("chat.completed", "빈 카드 하나 보내드렸습니다.", None)
        ]

    asyncio.run(exercise())


def test_direct_widget_part_and_tool_render_attach_one_widget(tmp_path) -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager, integrations = await _widget_manager(owner, widgets=[], results={})
        engine = WidgetEngine(integrations)
        widget_alias = tool_alias("widget.render")
        template = '<div class="empty-card"></div>'
        arguments = json.dumps(
            {"mode": "generated", "template": template, "data": {}},
            separators=(",", ":"),
        )
        final = json.dumps(
            {
                "version": 1,
                "chat": "빈 카드",
                "voice": "빈 카드",
                "parts": [
                    {"type": "text", "text": "빈 카드"},
                    {
                        "type": "widget",
                        "mode": "generated",
                        "template": template,
                        "data": {},
                    },
                ],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        provider = _ScriptedProvider(
            [
                {
                    "tool_calls": (
                        LLMToolCall(
                            id="call-widget",
                            name=widget_alias,
                            arguments=arguments,
                        ),
                    )
                },
                {"deltas": (final,)},
            ]
        )
        claim = _claim(owner)
        store = _FakeStore(claim=claim, history=[("user", "빈 카드 하나 만들어 줘")])
        worker, _ = _chat_worker(
            tmp_path,
            owner,
            claim,
            store,
            provider,
            engine=engine,
            manager=manager,
        )

        assert await worker.tick() is True
        stored = store.parts[-1]
        assert stored[0] == TextPart(text="빈 카드")
        widgets = [part for part in stored if isinstance(part, WidgetRecord)]
        assert len(widgets) == 1
        assert widgets[0].part.html == template

    asyncio.run(exercise())


def test_chat_logging_includes_tool_attempt_voice_and_widget_part(
    tmp_path, caplog: pytest.LogCaptureFixture
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager, integrations = await _widget_manager(owner, widgets=[], results={})
        engine = WidgetEngine(integrations)
        widget_alias = tool_alias("widget.render")
        template = "<p>{{ x }}</p>"
        arguments = json.dumps(
            {"mode": "generated", "template": template, "data": {"x": "ok"}},
            separators=(",", ":"),
        )
        final = json.dumps(
            {
                "version": 1,
                "chat": "카드입니다.",
                "voice": "카드입니다.",
                "parts": [
                    {"type": "text", "text": "카드입니다."},
                    {
                        "type": "widget",
                        "mode": "generated",
                        "template": template,
                        "data": {"x": "ok"},
                    },
                ],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        provider = _ScriptedProvider(
            [
                {
                    "deltas": ("확인할게요. ",),
                    "tool_calls": (
                        LLMToolCall(
                            id="call-widget",
                            name=widget_alias,
                            arguments=arguments,
                        ),
                    ),
                },
                {"deltas": (final,)},
            ]
        )
        claim = _claim(owner)
        store = _FakeStore(claim=claim, history=[("user", "상태")])
        content_sink = _RecordingContentSink()
        worker, _ = _chat_worker(
            tmp_path,
            owner,
            claim,
            store,
            provider,
            engine=engine,
            manager=manager,
            chat_logging=True,
            content_sink=content_sink,
        )

        with caplog.at_level(logging.INFO, logger="pda_worker.chat"):
            assert await worker.tick() is True

        assert len(content_sink.records) == 2
        attempt_records = [
            record
            for record in content_sink.records
            if record["status"] == "tool_call"
        ]
        assert len(attempt_records) == 1
        attempt = attempt_records[0]
        assert attempt["content"] is True
        assert attempt["category"] == ContentCategory.CHAT_LOGGING.value
        assert attempt["assistant_response"] == "확인할게요. "
        assert attempt["attempt"] == 1
        assert attempt["tool_calls"] == [
            {
                "id": "call-widget",
                "name": widget_alias,
                "arguments": arguments,
            }
        ]
        final_records = [
            record
            for record in content_sink.records
            if record["status"] == "completed"
        ]
        assert len(final_records) == 1
        final_record = final_records[0]
        assert final_record["content"] is True
        assert final_record["category"] == ContentCategory.CHAT_LOGGING.value
        assert final_record["user_message"] == "상태"
        assert final_record["assistant_response"] == final
        assert final_record["trace"]["trace_id"] == str(claim.turn.trace_id)
        assert final_record["trace"]["turn_id"] == str(claim.turn.id)
        assert final_record["trace"]["job_id"] == str(claim.turn.id)
        assert final_record["trace"]["request_id"] == str(claim.request_id)

        messages = [
            record.getMessage()
            for record in caplog.records
            if record.name == "pda_worker.chat"
        ]
        for prefix in ("chat_attempt", "chat_voice", "chat_part", "chat_response"):
            assert not any(message.startswith(prefix) for message in messages)
        assert "확인할게요." not in caplog.text
        assert "카드입니다." not in caplog.text
        assert final not in caplog.text
        assert "<p>{{ x }}</p>" not in caplog.text
        assert "상태" not in caplog.text

    asyncio.run(exercise())


@pytest.mark.parametrize("flag", ["ephemeral", "temporary"])
def test_chat_logging_omits_widget_response_logs_for_nonpersistent_turns(
    tmp_path, caplog: pytest.LogCaptureFixture, flag: str
) -> None:
    async def exercise() -> None:
        owner = uuid4()
        manager, integrations = await _widget_manager(owner, widgets=[], results={})
        engine = WidgetEngine(integrations)
        widget_alias = tool_alias("widget.render")
        arguments = json.dumps(
            {
                "mode": "generated",
                "template": "<p>{{ x }}</p>",
                "data": {"x": "secret"},
            },
            separators=(",", ":"),
        )
        final = json.dumps(
            {
                "version": 1,
                "chat": "카드입니다.",
                "voice": "카드입니다.",
                "parts": [
                    {"type": "text", "text": "카드입니다."},
                    {
                        "type": "widget",
                        "mode": "generated",
                        "template": "<p>{{ x }}</p>",
                        "data": {"x": "secret"},
                    },
                ],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        provider = _ScriptedProvider(
            [
                {
                    "tool_calls": (
                        LLMToolCall(
                            id="call-widget",
                            name=widget_alias,
                            arguments=arguments,
                        ),
                    )
                },
                {"deltas": (final,)},
            ]
        )
        claim = replace(_claim(owner), **{flag: True})
        store = _FakeStore(claim=claim, history=[("user", "비밀 요청")])
        worker, _ = _chat_worker(
            tmp_path,
            owner,
            claim,
            store,
            provider,
            engine=engine,
            manager=manager,
            chat_logging=True,
        )

        with caplog.at_level(logging.INFO, logger="pda_worker.chat"):
            assert await worker.tick() is True

        messages = [
            record.getMessage()
            for record in caplog.records
            if record.name == "pda_worker.chat"
        ]
        for prefix in ("chat_attempt", "chat_voice", "chat_part", "chat_response"):
            assert not any(message.startswith(prefix) for message in messages)
        assert "secret" not in caplog.text

    asyncio.run(exercise())
