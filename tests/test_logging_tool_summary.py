"""Tool call structured summary and tool_io_scope content capture (LOG-29)."""

from __future__ import annotations

import asyncio
import io
import json
import logging
from collections.abc import Iterator, Mapping
from typing import Any, Literal
from uuid import uuid4

import pytest
from pydantic import JsonValue

from pda_agent_runtime.tool_outcomes import (
    TOOL_CALL_SUMMARY_EVENT,
    ToolOutcome,
    emit_tool_call_summary,
)
from pda_logging import LoggingRuntimeConfig, configure_logging, shutdown_logging
from pda_logging.content import (
    ContentCaptureConfig,
    ContentCapturePolicy,
    ContentCategory,
)
from pda_logging.context import clear_trace, trace_scope
from pda_logging.testing import MemoryCaptureSink
from pda_persistence.tools import MemoryToolStore
from pda_providers.llm import LLMToolCall
from pda_security.service import ToolService
from pda_security.tools import (
    Effect,
    Policy,
    Principal,
    RegisteredTool,
    ToolArguments,
    ToolDefinition,
    ToolRegistry,
    Trace,
    content_hash,
)
from pda_worker.chat_tools import build_chat_tool_session, tool_alias


class _ValueArguments(ToolArguments):
    value: str = ""


class _RecordingContentSink:
    def __init__(self) -> None:
        self.records: list[dict[str, Any]] = []

    def write_content(self, record: Mapping[str, Any]) -> None:
        self.records.append(dict(record))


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


def _principal(owner) -> Principal:
    return Principal(
        owner_id=owner,
        session_id=None,
        mode="enforce",
        authenticated=True,
        role="owner",
        source="agent",
    )


def _fixture_tool(
    *,
    tool_id: str = "fixture",
    effect: Effect = Effect.TASK_READ,
    invoke=None,
) -> RegisteredTool:
    async def default_invoke(
        arguments: ToolArguments, trace: Trace
    ) -> dict[str, JsonValue]:
        del arguments, trace
        return {"state": "ok", "note": "synthetic-default-result-528"}

    return RegisteredTool(
        ToolDefinition(
            tool_id=tool_id,
            effect=effect,
            argument_type=_ValueArguments,
            roles=frozenset({"owner"}),
            resources=frozenset({"tasks"}),
        ),
        invoke or default_invoke,
    )


def test_tool_call_summary_emits_all_approved_fields_once(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture
    for _ in range(2):
        emit_tool_call_summary(
            tool_call_id="call-summary-528",
            tool_id="monitoring.status",
            request_id="request-528",
            trace_id="trace-528",
            attempt=2,
            outcome=ToolOutcome.SUCCEEDED,
            reason="succeeded",
            duration_ms=14,
            effect_class="read",
            policy_version=4,
            retry_index=1,
            has_structured_content=True,
            is_error=False,
        )

    events = [event for event in sink.events if event.event == TOOL_CALL_SUMMARY_EVENT]
    assert len(events) == 1
    event = events[0]
    assert event.fields == {
        "tool_call_id": "call-summary-528",
        "tool_id": "monitoring.status",
        "request_id": "request-528",
        "trace_id": "trace-528",
        "attempt": 2,
        "effect_class": "read",
        "outcome": "succeeded",
        "reason": "succeeded",
        "duration_ms": 14,
        "policy_version": 4,
        "retry_index": 1,
        "has_structured_content": True,
        "is_error": False,
    }


def test_chat_tool_summary_includes_policy_version_and_trace_counters(
    capture: tuple[MemoryCaptureSink, io.StringIO],
) -> None:
    sink, _ = capture

    async def exercise() -> None:
        owner = uuid4()

        async def invoke(
            arguments: ToolArguments, trace: Trace
        ) -> dict[str, JsonValue]:
            del arguments, trace
            return {"state": "ok", "note": "synthetic-summary-result-528"}

        service = ToolService(
            MemoryToolStore(),
            ToolRegistry([_fixture_tool(invoke=invoke)]),
            policy=Policy(version=7),
        )
        session = await build_chat_tool_session(
            service,
            owner,
            principal=_principal(owner),
            correlation_id=uuid4(),
            job_id=uuid4(),
            result_allowlists={"fixture": {"state", "note"}},
        )
        assert session is not None
        with trace_scope(attempt=2, retry_index=3):
            await session.execute(
                LLMToolCall(
                    id="call-summary-chat-528",
                    name=tool_alias("fixture"),
                    arguments='{"value":"x"}',
                ),
                request_id=uuid4(),
            )

    asyncio.run(exercise())

    events = [event for event in sink.events if event.event == TOOL_CALL_SUMMARY_EVENT]
    assert len(events) == 1
    summary = events[0]
    assert summary.fields["tool_id"] == "fixture"
    assert summary.fields["effect_class"] == "read"
    assert summary.fields["outcome"] == "succeeded"
    assert summary.fields["reason"] == "succeeded"
    assert summary.fields["policy_version"] == 7
    assert summary.fields["attempt"] == 2
    assert summary.fields["retry_index"] == 3
    assert summary.fields["has_structured_content"] is True
    assert summary.fields["is_error"] is False
    assert isinstance(summary.fields["duration_ms"], int)


@pytest.mark.parametrize("log_tool_io", [False, True])
@pytest.mark.parametrize("scope", ["off", "args", "result", "both"])
@pytest.mark.parametrize("ephemeral", [False, True])
def test_tool_io_scope_controls_content_sink_capture(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    log_tool_io: bool,
    scope: Literal["off", "args", "result", "both"],
    ephemeral: bool,
) -> None:
    sink, stream = capture
    content_sink = _RecordingContentSink()
    config = ContentCaptureConfig(log_tool_io=log_tool_io, tool_io_scope=scope)
    content_policy = ContentCapturePolicy(config, content_sink)

    async def exercise() -> None:
        owner = uuid4()

        async def invoke(
            arguments: ToolArguments, trace: Trace
        ) -> dict[str, JsonValue]:
            del arguments, trace
            return {"state": "ok", "note": "synthetic-content-result-528"}

        service = ToolService(
            MemoryToolStore(),
            ToolRegistry([_fixture_tool(invoke=invoke)]),
        )
        session = await build_chat_tool_session(
            service,
            owner,
            principal=_principal(owner),
            correlation_id=uuid4(),
            job_id=uuid4(),
            result_allowlists={"fixture": {"state", "note"}},
            content_policy=content_policy,
            ephemeral=ephemeral,
        )
        assert session is not None
        await session.execute(
            LLMToolCall(
                id=f"call-{log_tool_io}-{scope}-{ephemeral}-528",
                name=tool_alias("fixture"),
                arguments='{"value":"synthetic-content-argument-528"}',
            ),
            request_id=uuid4(),
        )

    asyncio.run(exercise())

    expected: list[str] = []
    if log_tool_io and not ephemeral:
        if scope in ("args", "both"):
            expected.append(ContentCategory.TOOL_ARGS.value)
        if scope in ("result", "both"):
            expected.append(ContentCategory.TOOL_RESULT.value)
    assert [record["category"] for record in content_sink.records] == expected
    assert all(record["content"] is True for record in content_sink.records)

    serialized_records = [
        json.dumps(record, ensure_ascii=False) for record in content_sink.records
    ]
    args_text = "\n".join(
        text
        for text, record in zip(serialized_records, content_sink.records, strict=True)
        if record["category"] == ContentCategory.TOOL_ARGS.value
    )
    result_text = "\n".join(
        text
        for text, record in zip(serialized_records, content_sink.records, strict=True)
        if record["category"] == ContentCategory.TOOL_RESULT.value
    )
    if ContentCategory.TOOL_ARGS.value in expected:
        assert "synthetic-content-argument-528" in args_text
    else:
        assert "synthetic-content-argument-528" not in args_text
    if ContentCategory.TOOL_RESULT.value in expected:
        assert "synthetic-content-result-528" in result_text
    else:
        assert "synthetic-content-result-528" not in result_text

    tool_event_text = "\n".join(
        event.to_json() for event in sink.events if event.component == "tool"
    )
    operational_text = "\n".join(event.to_json() for event in sink.events)
    operational_text += stream.getvalue()
    assert "synthetic-content-argument-528" not in operational_text
    assert "synthetic-content-result-528" not in operational_text
    assert "result_sha256" not in tool_event_text
    digest = content_hash({"state": "ok", "note": "synthetic-content-result-528"})
    assert digest not in operational_text


def test_operational_logs_never_contain_tool_io_hashes_or_external_exception_text(
    capture: tuple[MemoryCaptureSink, io.StringIO],
    caplog: pytest.LogCaptureFixture,
) -> None:
    sink, stream = capture
    content_sink = _RecordingContentSink()
    content_policy = ContentCapturePolicy(
        ContentCaptureConfig(log_tool_io=True, tool_io_scope="both"),
        content_sink,
    )

    async def exercise() -> None:
        owner = uuid4()

        async def succeed(
            arguments: ToolArguments, trace: Trace
        ) -> dict[str, JsonValue]:
            del arguments, trace
            return {"state": "ok", "note": "synthetic-result-528"}

        async def fail(
            arguments: ToolArguments, trace: Trace
        ) -> dict[str, JsonValue]:
            del arguments, trace
            raise OSError("synthetic external exception detail 528")

        service = ToolService(
            MemoryToolStore(),
            ToolRegistry(
                [
                    _fixture_tool(tool_id="fixture", invoke=succeed),
                    _fixture_tool(tool_id="failing", invoke=fail),
                ]
            ),
        )
        session = await build_chat_tool_session(
            service,
            owner,
            principal=_principal(owner),
            correlation_id=uuid4(),
            job_id=uuid4(),
            result_allowlists={
                "fixture": {"state", "note"},
                "failing": {"state", "note"},
            },
            content_policy=content_policy,
        )
        assert session is not None
        await session.execute(
            LLMToolCall(
                id="call-success-528",
                name=tool_alias("fixture"),
                arguments='{"value":"synthetic-argument-528"}',
            ),
            request_id=uuid4(),
        )
        await session.execute(
            LLMToolCall(
                id="call-fail-528",
                name=tool_alias("failing"),
                arguments='{"value":"synthetic-failing-argument-528"}',
            ),
            request_id=uuid4(),
        )

    with caplog.at_level(logging.INFO):
        asyncio.run(exercise())

    summaries = [
        event for event in sink.events if event.event == TOOL_CALL_SUMMARY_EVENT
    ]
    assert len(summaries) == 2

    tool_event_text = "\n".join(
        event.to_json() for event in sink.events if event.component == "tool"
    )
    operational_text = "\n".join(event.to_json() for event in sink.events)
    operational_text += stream.getvalue()
    operational_text += caplog.text
    digest = content_hash({"state": "ok", "note": "synthetic-result-528"})
    for sentinel in (
        "synthetic-argument-528",
        "synthetic-result-528",
        "synthetic-failing-argument-528",
        "synthetic external exception detail 528",
        digest,
    ):
        assert sentinel not in operational_text
    assert "result_sha256" not in tool_event_text

    content_text = json.dumps(content_sink.records, ensure_ascii=False)
    assert "synthetic-argument-528" in content_text
    assert "synthetic-result-528" in content_text
